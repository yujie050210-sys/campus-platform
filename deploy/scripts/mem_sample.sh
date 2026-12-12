#!/usr/bin/env bash
set -euo pipefail
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEPLOY_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
ROOT="$(cd -- "$DEPLOY_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$DEPLOY_DIR/.env.example}"
COMPOSE_FILE="${COMPOSE_FILE:-$DEPLOY_DIR/docker-compose.yml}"
PROJECT="${PROJECT:-m1c2}"
dc() {
    local files=(-f "$COMPOSE_FILE")
    if [[ -n "${STRESS_COMPOSE_FILE:-}" ]]; then files+=(-f "$STRESS_COMPOSE_FILE"); fi
    (cd "$ROOT" && docker compose --env-file "$ENV_FILE" "${files[@]}" -p "$PROJECT" "$@")
}
# Read only the fields needed by this probe; full inspect contains credentials.
INSPECT_FORMAT='{"Id":{{json .Id}},"Name":{{json .Name}},"Config":{"Labels":{"com.docker.compose.service":{{json (index .Config.Labels "com.docker.compose.service")}}}},"HostConfig":{"Memory":{{.HostConfig.Memory}}},"State":{"OOMKilled":{{.State.OOMKilled}},"Running":{{.State.Running}}},"RestartCount":{{.RestartCount}}}'
inspect_state() {
    docker inspect --format "$INSPECT_FORMAT" "${ids[@]}" | "$PYTHON" -c 'import json,sys; print(json.dumps([json.loads(line) for line in sys.stdin if line.strip()]))'
}

LABEL=""
INTERVAL=5
OUT_DIR=""
COUNT=""
STOP_FILE=""
while (( $# )); do
    case "$1" in
        --label) LABEL="${2:?}"; shift 2 ;;
        --interval) INTERVAL="${2:?}"; shift 2 ;;
        --out-dir) OUT_DIR="${2:?}"; shift 2 ;;
        --count) COUNT="${2:?}"; shift 2 ;;
        --stop-file) STOP_FILE="${2:?}"; shift 2 ;;
        *) echo "Unknown argument: $1" >&2; exit 2 ;;
    esac
done
[[ "$LABEL" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$ ]] || { echo 'Invalid --label' >&2; exit 2; }
[[ -n "$OUT_DIR" ]] || { echo '--out-dir is required' >&2; exit 2; }
[[ "$INTERVAL" =~ ^[0-9]+([.][0-9]+)?$ && ! "$INTERVAL" =~ ^0+([.]0+)?$ ]] || { echo '--interval must be positive' >&2; exit 2; }
[[ ( -n "$COUNT" && -z "$STOP_FILE" ) || ( -z "$COUNT" && -n "$STOP_FILE" ) ]] || { echo 'Choose --count OR --stop-file' >&2; exit 2; }
[[ -z "$COUNT" || "$COUNT" =~ ^[1-9][0-9]*$ ]] || exit 2
mkdir -p -- "$OUT_DIR"
OUT_DIR="$(cd -- "$OUT_DIR" && pwd)"
PYTHON="${PYTHON:-}"
if [[ -z "$PYTHON" ]]; then
    if [[ -x "$ROOT/.venv/Scripts/python.exe" ]]; then
        PYTHON="$ROOT/.venv/Scripts/python.exe"
    else
        PYTHON=python3
    fi
fi
epoch_ns() { "$PYTHON" -c 'import time; print(time.time_ns())'; }
PROC_STARTED="$(epoch_ns)"
services=(caddy postgres redis api worker)
ids=()
for service in "${services[@]}"; do
    id="$(dc ps -q "$service")"
    id="${id//$'\r'/}"
    [[ -n "$id" && "$id" != *$'\n'* ]] || { echo "Missing/ambiguous service: $service" >&2; exit 1; }
    ids+=("$id")
done
RAW="$OUT_DIR/$LABEL.raw.tsv"
CGROUP_RAW="$OUT_DIR/$LABEL.cgroup.tsv"
printf 'epoch_ns\tdocker_stats_json\n' > "$RAW"
printf 'epoch_ns\tservice\tstatus\tmemory_current_bytes\tmemory_peak_bytes\toom\toom_kill\treason\n' > "$CGROUP_RAW"
inspect_state > "$OUT_DIR/$LABEL.inspect-before.json"
HOST_KIND="$(uname -s)"
case "$HOST_KIND" in
    Linux) CGROUP_REASON="" ;;
    MINGW*|MSYS*|CYGWIN*) CGROUP_REASON="windows_host_cgroup_v2_unavailable" ;;
    *) CGROUP_REASON="non_linux_host_cgroup_v2_unavailable" ;;
esac

cgroup_sample() {
    local epoch="$1" index service output
    for index in "${!services[@]}"; do
        service="${services[$index]}"
        if [[ -n "$CGROUP_REASON" ]]; then
            printf '%s\t%s\tunavailable\t\t\t\t\t%s\n' "$epoch" "$service" "$CGROUP_REASON" >> "$CGROUP_RAW"
            continue
        fi
        if output="$(docker exec "${ids[$index]}" sh -c '
            base=/sys/fs/cgroup
            if [ -r "$base/memory.current" ] && [ -r "$base/memory.peak" ] && [ -r "$base/memory.events" ]; then
                current=$(cat "$base/memory.current")
                peak=$(cat "$base/memory.peak")
                oom=$(awk '\''$1 == "oom" {print $2}'\'' "$base/memory.events")
                killed=$(awk '\''$1 == "oom_kill" {print $2}'\'' "$base/memory.events")
                printf "available\t%s\t%s\t%s\t%s\t\n" "$current" "$peak" "$oom" "$killed"
            else
                printf "unavailable\t\t\t\t\tcgroup_v2_files_not_readable\n"
            fi' 2> "$OUT_DIR/$LABEL.cgroup-$service.stderr")"; then
            printf '%s\t%s\t%s\n' "$epoch" "$service" "${output%$'\r'}" >> "$CGROUP_RAW"
        else
            printf '%s\t%s\terror\t\t\t\t\tdocker_exec_failed\n' "$epoch" "$service" >> "$CGROUP_RAW"
        fi
    done
}

# A real pre-load baseline distinguishes lifetime counters from this run.
cgroup_sample "$PROC_STARTED"
sample() {
    local output epoch line
    output="$(docker stats --no-stream --format '{{json .}}' "${ids[@]}")"
    epoch="$(epoch_ns)"
    while IFS= read -r line; do
        printf '%s\t%s\n' "$epoch" "${line%$'\r'}" >> "$RAW"
    done <<< "$output"
    cgroup_sample "$epoch"
}
n=0
while :; do
    sample
    n=$((n + 1))
    if (( n == 1 )); then touch "$OUT_DIR/$LABEL.ready"; fi
    if [[ -n "$COUNT" ]] && (( n >= COUNT )); then break; fi
    if [[ -n "$STOP_FILE" && -f "$STOP_FILE" ]]; then
        sample
        break
    fi
    sleep "$INTERVAL"
done
inspect_state > "$OUT_DIR/$LABEL.inspect.json"
PROC_ENDED="$(epoch_ns)"
(
cd -- "$OUT_DIR"
"$PYTHON" - "$LABEL" "$PROC_STARTED" "$PROC_ENDED" "$HOST_KIND" <<'PY'
import csv
import json
import math
from pathlib import Path
import re
import sys

label, started, ended, host_kind = sys.argv[1:]
expected_services = {"caddy", "postgres", "redis", "api", "worker"}
frozen_limits_mib = {"caddy": 96, "postgres": 1280, "redis": 192, "api": 512, "worker": 512}
samples = {}
service_peaks = {}
units = {"B": 1 / 1024**2, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024,
         "TiB": 1024**2, "kB": 1000 / 1024**2, "MB": 1000**2 / 1024**2, "GB": 1000**3 / 1024**2}
before = json.loads(Path(label + ".inspect-before.json").read_text(encoding="utf-8-sig"))
after = json.loads(Path(label + ".inspect.json").read_text(encoding="utf-8-sig"))

def by_service(items):
    result = {}
    for item in items:
        service = item["Config"]["Labels"]["com.docker.compose.service"]
        if service in result:
            raise ValueError("Ambiguous compose service: " + service)
        result[service] = item
    if set(result) != expected_services:
        raise ValueError("Expected exactly five compose services")
    return result

before, after = by_service(before), by_service(after)
names = {item["Name"].lstrip("/"): service for service, item in after.items()}
for line in Path(label + ".raw.tsv").read_text(encoding="utf-8-sig").splitlines()[1:]:
    timestamp, raw = line.split("\t", 1)
    data = json.loads(raw)
    service = names[data["Name"]]
    usage = data["MemUsage"].split("/", 1)[0].strip()
    match = re.fullmatch(r"([\d.]+)\s*([A-Za-z]+)", usage)
    if match is None or match[2] not in units:
        raise ValueError("Unrecognized docker stats memory unit: " + usage)
    memory = float(match[1]) * units[match[2]]
    if not math.isfinite(memory) or memory < 0:
        raise ValueError("Invalid docker stats memory usage")
    sample = samples.setdefault(int(timestamp), {})
    if service in sample:
        raise ValueError("Duplicate service in one docker stats sample")
    sample[service] = memory
    service_peaks[service] = max(service_peaks.get(service, 0), memory)
if not samples or any(set(sample) != expected_services for sample in samples.values()):
    raise ValueError("Incomplete five-service sample")
totals = [{"epoch_ns": timestamp, "total_mib": sum(services.values())} for timestamp, services in sorted(samples.items())]
inspection = {}
for service in sorted(expected_services):
    initial, final = before[service], after[service]
    delta = final["RestartCount"] - initial["RestartCount"]
    limit = final["HostConfig"]["Memory"]
    inspection[service] = {
        "HostConfig.Memory": limit, "State.OOMKilled": final["State"]["OOMKilled"],
        "baseline_oom_killed": initial["State"]["OOMKilled"],
        "RestartCount": final["RestartCount"], "restart_baseline": initial["RestartCount"],
        "restart_delta": delta, "same_container": initial["Id"] == final["Id"],
        "running": final["State"]["Running"],
        "within_limit": limit > 0 and service_peaks[service] * 1024**2 <= limit,
        "frozen_limit_matches": limit == frozen_limits_mib[service] * 1024**2,
    }
cgroups = {service: [] for service in expected_services}
with Path(label + ".cgroup.tsv").open(encoding="utf-8-sig", newline="") as stream:
    for row in csv.DictReader(stream, delimiter="\t"):
        if row["service"] not in cgroups:
            raise ValueError("Unexpected cgroup service")
        cgroups[row["service"]].append(row)
cgroup_summary = {}
for service, observations in cgroups.items():
    available = [row for row in observations if row["status"] == "available"]
    if available:
        for row in available:
            for key in ("memory_current_bytes", "memory_peak_bytes", "oom", "oom_kill"):
                if not row[key].isdigit():
                    raise ValueError("Invalid cgroup counter for " + service)
        baseline, final = available[0], available[-1]
        oom_delta = int(final["oom"]) - int(baseline["oom"])
        kill_delta = int(final["oom_kill"]) - int(baseline["oom_kill"])
        complete = len(available) == len(observations)
        cgroup_summary[service] = {
            "status": "available" if complete else "partial", "scope": "container_cgroup_v2",
            "current_peak_bytes": max(int(row["memory_current_bytes"]) for row in available),
            "lifetime_memory_peak_bytes": max(int(row["memory_peak_bytes"]) for row in available),
            "memory_peak_baseline_bytes": int(baseline["memory_peak_bytes"]),
            "oom_baseline": int(baseline["oom"]), "oom_delta": oom_delta,
            "oom_kill_baseline": int(baseline["oom_kill"]), "oom_kill_delta": kill_delta,
            "zero_oom_during_run": complete and oom_delta == 0 and kill_delta == 0,
        }
    else:
        cgroup_summary[service] = {"status": "unavailable", "current_peak_bytes": None,
            "lifetime_memory_peak_bytes": None, "oom_delta": None, "oom_kill_delta": None,
            "zero_oom_during_run": None, "reasons": sorted({row["reason"] for row in observations})}
peak = max(item["total_mib"] for item in totals)
criteria = {
    "working_set_aggregate_lte_2592_mib": peak <= 2592,
    "each_service_within_mem_limit": all(item["within_limit"] for item in inspection.values()),
    "five_frozen_mem_limits_match": all(item["frozen_limit_matches"] for item in inspection.values()),
    "zero_restart_delta": all(item["restart_delta"] == 0 and item["same_container"] for item in inspection.values()),
    "no_docker_oom_killed": all(not item["State.OOMKilled"] and not item["baseline_oom_killed"] for item in inspection.values()),
    "all_services_running": all(item["running"] for item in inspection.values()),
    "no_observed_cgroup_oom": all(item.get("oom_delta") in (None, 0) and item.get("oom_kill_delta") in (None, 0) for item in cgroup_summary.values()),
}
cgroup_complete = all(item["status"] == "available" for item in cgroup_summary.values())
criteria["linux_cgroup_collection_complete"] = cgroup_complete if host_kind == "Linux" else True
working_set_passed = all(criteria.values())
full_oom_verified = cgroup_complete and all(item["zero_oom_during_run"] for item in cgroup_summary.values())
acceptance_passed = working_set_passed and full_oom_verified if cgroup_complete else None
status = "failed" if not working_set_passed else "passed" if acceptance_passed else "partial"
summary = {
    "label": label, "host_kind": host_kind, "sample_count": len(samples), "status": status,
    "first_sample_at": totals[0]["epoch_ns"], "last_sample_at": totals[-1]["epoch_ns"],
    "proc_started_at": int(started), "proc_ended_at": int(ended),
    "per_sample_total": totals, "per_service_peak": service_peaks,
    "per_sample_total_peak": peak,
    "per_service_peak_sum": sum(service_peaks.values()),
    "inspect": inspection, "cgroup_v2": cgroup_summary, "criteria": criteria,
    "b3_working_set_passed": working_set_passed, "b3_acceptance_passed": acceptance_passed,
    "full_cgroup_zero_oom_verified": full_oom_verified,
    "native_linux_b4": {"status": "not_evaluated", "host_2867_mib_passed": None,
                         "reason": "Native Linux host/cgroup memory.peak and host total require the separate authorized B4 run."},
    "definitions": {"docker_stats": "Docker no-stream working set, not native cgroup memory.current/peak.",
                    "restart": "End RestartCount minus pre-sample baseline; container replacement invalidates the result.",
                    "cgroup_peak": "Lifetime kernel peak is recorded with baseline; it is not attributed entirely to this run.",
                    "cgroup_unavailable": "Unavailable counters remain null; Windows observations never fabricate zero."},
}
Path(label + ".summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
print(json.dumps({"b3_working_set_passed": summary["b3_working_set_passed"], "sample_count": len(samples),
                  "b3_acceptance_passed": acceptance_passed, "status": status,
                  "per_sample_total_peak": peak, "criteria": criteria}, indent=2))
raise SystemExit(1 if status == "failed" else 3 if status == "partial" else 0)
PY
)
