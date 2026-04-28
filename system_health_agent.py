import argparse
import json
import os
import platform
import socket
import statistics
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import psutil


@dataclass
class CPUMetrics:
    usage_percent: float
    per_core_percent: List[float]
    load_per_core: Optional[Tuple[float, float, float]]


@dataclass
class MemoryMetrics:
    total_gb: float
    available_gb: float
    used_gb: float
    percent_used: float
    swap_total_gb: float
    swap_used_gb: float
    swap_percent_used: float


@dataclass
class DiskPartitionMetrics:
    mountpoint: str
    filesystem: str
    total_gb: float
    used_gb: float
    percent_used: float


@dataclass
class NetworkInterfaceMetrics:
    is_up: bool
    speed_mbps: Optional[float]
    mtu: Optional[int]
    duplex: Optional[str]
    bytes_sent_mb: float
    bytes_recv_mb: float


@dataclass
class ConnectivityProbe:
    target: str
    port: int
    attempts: int
    successes: int
    min_latency_ms: Optional[float]
    max_latency_ms: Optional[float]
    avg_latency_ms: Optional[float]


@dataclass
class HealthThresholds:
    cpu_percent: float = 85.0
    memory_percent: float = 85.0
    swap_percent: float = 70.0
    disk_percent: float = 90.0
    battery_percent: float = 20.0
    min_connectivity_success_rate: float = 0.5


def bytes_to_gb(value: float) -> float:
    return round(value / (1024 ** 3), 2)


def bytes_to_mb(value: float) -> float:
    return round(value / (1024 ** 2), 2)


def collect_cpu_metrics() -> CPUMetrics:
    usage_percent = psutil.cpu_percent(interval=1.0)
    per_core_percent = psutil.cpu_percent(interval=None, percpu=True)
    load_per_core: Optional[Tuple[float, float, float]]
    try:
        load1, load5, load15 = os.getloadavg()
        cpu_count = psutil.cpu_count() or 1
        load_per_core = (
            round(load1 / cpu_count, 2),
            round(load5 / cpu_count, 2),
            round(load15 / cpu_count, 2),
        )
    except (AttributeError, OSError):
        load_per_core = None
    return CPUMetrics(
        usage_percent=round(usage_percent, 2),
        per_core_percent=[round(value, 2) for value in per_core_percent],
        load_per_core=load_per_core,
    )


def collect_memory_metrics() -> MemoryMetrics:
    vm = psutil.virtual_memory()
    try:
        sm = psutil.swap_memory()
    except PermissionError:
        sm = None
    return MemoryMetrics(
        total_gb=bytes_to_gb(vm.total),
        available_gb=bytes_to_gb(vm.available),
        used_gb=bytes_to_gb(vm.used),
        percent_used=round(vm.percent, 2),
        swap_total_gb=bytes_to_gb(sm.total) if sm else 0.0,
        swap_used_gb=bytes_to_gb(sm.used) if sm else 0.0,
        swap_percent_used=round(sm.percent, 2) if sm else 0.0,
    )


def collect_disk_metrics() -> List[DiskPartitionMetrics]:
    partitions = []
    seen_mounts = set()
    for partition in psutil.disk_partitions(all=False):
        # Skip duplicates or inaccessible mount points
        if partition.mountpoint in seen_mounts:
            continue
        seen_mounts.add(partition.mountpoint)
        try:
            usage = psutil.disk_usage(partition.mountpoint)
        except PermissionError:
            continue
        partitions.append(
            DiskPartitionMetrics(
                mountpoint=partition.mountpoint,
                filesystem=partition.fstype,
                total_gb=bytes_to_gb(usage.total),
                used_gb=bytes_to_gb(usage.used),
                percent_used=round(usage.percent, 2),
            )
        )
    return partitions


def get_duplex_name(duplex_value: int) -> Optional[str]:
    duplex_map = {
        psutil.NIC_DUPLEX_FULL: "full",
        psutil.NIC_DUPLEX_HALF: "half",
        psutil.NIC_DUPLEX_UNKNOWN: None,
    }
    return duplex_map.get(duplex_value)


def collect_network_metrics() -> Dict[str, NetworkInterfaceMetrics]:
    stats = psutil.net_if_stats()
    counters = psutil.net_io_counters(pernic=True)

    metrics = {}
    for name, stat in stats.items():
        counter = counters.get(name)
        metrics[name] = NetworkInterfaceMetrics(
            is_up=stat.isup,
            speed_mbps=stat.speed if stat.speed > 0 else None,
            mtu=getattr(stat, "mtu", None),
            duplex=get_duplex_name(stat.duplex),
            bytes_sent_mb=bytes_to_mb(counter.bytes_sent) if counter else 0.0,
            bytes_recv_mb=bytes_to_mb(counter.bytes_recv) if counter else 0.0,
        )
    return metrics


def probe_target(host: str, port: int, attempts: int = 4, timeout: float = 2.0) -> ConnectivityProbe:
    latencies: List[float] = []
    successes = 0
    for _ in range(attempts):
        start = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=timeout):
                pass
            elapsed = (time.perf_counter() - start) * 1000
            latencies.append(elapsed)
            successes += 1
        except (OSError, socket.timeout):
            continue
    if latencies:
        min_latency = round(min(latencies), 2)
        max_latency = round(max(latencies), 2)
        avg_latency = round(statistics.mean(latencies), 2)
    else:
        min_latency = max_latency = avg_latency = None
    return ConnectivityProbe(
        target=host,
        port=port,
        attempts=attempts,
        successes=successes,
        min_latency_ms=min_latency,
        max_latency_ms=max_latency,
        avg_latency_ms=avg_latency,
    )


def collect_connectivity_metrics() -> List[ConnectivityProbe]:
    probes = [
        ("1.1.1.1", 53),
        ("8.8.8.8", 53),
        ("www.google.com", 443),
    ]
    return [probe_target(host, port) for host, port in probes]


def collect_uptime() -> Optional[float]:
    try:
        boot_time = psutil.boot_time()
    except PermissionError:
        return None
    return round((time.time() - boot_time) / 3600, 2)


def collect_battery_metrics() -> Optional[Dict[str, float]]:
    try:
        battery = psutil.sensors_battery()
    except AttributeError:
        battery = None
    if not battery:
        return None
    return {
        "percent": round(battery.percent, 2),
        "secs_left": battery.secsleft,
        "power_plugged": battery.power_plugged,
    }


def collect_temperature_metrics() -> Optional[Dict[str, object]]:
    command = ["powermetrics", "--samplers", "smc", "-n", "1"]
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
    except (FileNotFoundError, subprocess.SubprocessError):
        return None

    output = f"{result.stdout}\n{result.stderr}"
    temperatures = []
    for line in output.splitlines():
        if "CPU die temperature" in line or "GPU die temperature" in line:
            parts = line.split(":", 1)
            if len(parts) != 2:
                continue
            label = parts[0].strip()
            raw_value = parts[1].strip().split(" ")[0]
            try:
                value = float(raw_value.replace("C", ""))
            except ValueError:
                continue
            temperatures.append({"sensor": label, "celsius": value})

    if not temperatures:
        return None
    return {"sensors": temperatures}


def build_report() -> Dict[str, object]:
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "system": {
            "host": platform.node(),
            "os": platform.platform(),
            "uptime_hours": collect_uptime(),
        },
        "cpu": asdict(collect_cpu_metrics()),
        "memory": asdict(collect_memory_metrics()),
        "disk": [asdict(part) for part in collect_disk_metrics()],
        "network_interfaces": {
            name: asdict(data) for name, data in collect_network_metrics().items()
        },
        "connectivity": [asdict(probe) for probe in collect_connectivity_metrics()],
        "battery": collect_battery_metrics(),
        "temperature": collect_temperature_metrics(),
    }


def evaluate_health(report: Dict[str, object], thresholds: HealthThresholds) -> List[Dict[str, str]]:
    alerts: List[Dict[str, str]] = []

    cpu = report["cpu"]
    if cpu["usage_percent"] >= thresholds.cpu_percent:
        alerts.append(
            {
                "severity": "warning",
                "component": "cpu",
                "message": f"CPU usage is high at {cpu['usage_percent']}%",
            }
        )

    memory = report["memory"]
    if memory["percent_used"] >= thresholds.memory_percent:
        alerts.append(
            {
                "severity": "warning",
                "component": "memory",
                "message": f"Memory usage is high at {memory['percent_used']}%",
            }
        )
    if memory["swap_percent_used"] >= thresholds.swap_percent and memory["swap_total_gb"] > 0:
        alerts.append(
            {
                "severity": "warning",
                "component": "swap",
                "message": f"Swap usage is elevated at {memory['swap_percent_used']}%",
            }
        )

    for disk in report["disk"]:
        if disk["percent_used"] >= thresholds.disk_percent:
            alerts.append(
                {
                    "severity": "critical",
                    "component": f"disk:{disk['mountpoint']}",
                    "message": f"Disk usage at {disk['mountpoint']} is {disk['percent_used']}%",
                }
            )

    battery = report.get("battery")
    if battery and not battery["power_plugged"] and battery["percent"] <= thresholds.battery_percent:
        alerts.append(
            {
                "severity": "warning",
                "component": "battery",
                "message": f"Battery is low at {battery['percent']}% and not charging",
            }
        )

    for probe in report["connectivity"]:
        success_rate = probe["successes"] / probe["attempts"] if probe["attempts"] else 0.0
        if success_rate < thresholds.min_connectivity_success_rate:
            alerts.append(
                {
                    "severity": "critical",
                    "component": f"connectivity:{probe['target']}:{probe['port']}",
                    "message": f"Connectivity probe to {probe['target']}:{probe['port']} succeeded {probe['successes']} of {probe['attempts']} times",
                }
            )

    return alerts


def print_console_summary(report: Dict[str, object], alerts: List[Dict[str, str]]) -> None:
    timestamp = report["timestamp"]
    cpu = report["cpu"]["usage_percent"]
    memory = report["memory"]["percent_used"]
    disks = ", ".join(
        f"{disk['mountpoint']}={disk['percent_used']}%" for disk in report["disk"]
    ) or "no-disks"
    connectivity = ", ".join(
        f"{probe['target']}:{probe['port']}={probe['successes']}/{probe['attempts']}"
        for probe in report["connectivity"]
    )
    print(
        f"[{timestamp}] CPU={cpu}% MEM={memory}% DISK[{disks}] NET[{connectivity}] ALERTS={len(alerts)}",
        flush=True,
    )
    for alert in alerts:
        print(
            f"  - {alert['severity'].upper()} {alert['component']}: {alert['message']}",
            flush=True,
        )


def run_agent(interval: int, json_output: bool, log_file: Optional[str], once: bool) -> None:
    thresholds = HealthThresholds()

    while True:
        report = build_report()
        alerts = evaluate_health(report, thresholds)
        payload = {
            "report": report,
            "alerts": alerts,
            "healthy": len(alerts) == 0,
        }

        if json_output:
            print(json.dumps(payload, indent=2), flush=True)
        else:
            print_console_summary(report, alerts)

        if log_file:
            with open(log_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(payload) + "\n")

        if once:
            break
        time.sleep(interval)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Continuously probe laptop health and print alerts."
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=30,
        help="Seconds to wait between health probes (default: 30)",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print each probe as JSON instead of a compact console summary",
    )
    parser.add_argument(
        "--log-file",
        help="Optional path to append newline-delimited JSON probe results",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single probe and exit",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    run_agent(
        interval=max(1, args.interval),
        json_output=args.json,
        log_file=args.log_file,
        once=args.once,
    )


if __name__ == "__main__":
    main()
