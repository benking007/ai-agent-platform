"""
系统状态 API — 插件、资源、端口、服务
"""

import logging
import os
import json
import re
import subprocess
import time
from pathlib import Path
from datetime import datetime

from fastapi import APIRouter
from fastapi.responses import JSONResponse

logger = logging.getLogger("dashboard.system")
router = APIRouter(prefix="/api/system", tags=["system"])

PLUGINS_DIR = Path("/root/.config/opencode/plugins")

def _systemd_status(name: str) -> dict:
    """查询 systemd 服务状态。"""
    try:
        r = subprocess.run(
            ["systemctl", "is-active", name], capture_output=True, text=True, timeout=3
        )
        active = r.stdout.strip() == "active"
        r2 = subprocess.run(
            ["systemctl", "show", name, "-p", "MainPID", "-p", "MemoryCurrent", "-p", "CPUUsageNSec"],
            capture_output=True, text=True, timeout=3,
        )
        pid = ""; mem = ""; cpu_ns = ""
        for line in r2.stdout.strip().split("\n"):
            if line.startswith("MainPID="): pid = line.split("=", 1)[1]
            elif line.startswith("MemoryCurrent="): mem = line.split("=", 1)[1]
            elif line.startswith("CPUUsageNSec="): cpu_ns = line.split("=", 1)[1]
        mem_mb = round(int(mem) / (1024 * 1024), 1) if mem and mem.isdigit() else 0
        cpu_s = round(int(cpu_ns) / 1e9, 1) if cpu_ns and cpu_ns.lstrip("-").isdigit() else 0
        return {"active": active, "pid": int(pid) if pid and pid.isdigit() and int(pid) > 0 else 0, "memMb": mem_mb, "cpuSec": cpu_s}
    except (subprocess.TimeoutExpired, OSError, ValueError):
        return {"active": False, "pid": 0, "memMb": 0, "cpuSec": 0}


# 已知的系统服务与插件映射
SERVICE_PLUGIN_MAP = {
    "fin-data": "fin-data",
    "system-dashboard": "system-dashboard",
    "agent-cron": "agent-cron",
    "im-hub": "im-hub",
}
_PLUGIN_TO_SERVICE = {v: k for k, v in SERVICE_PLUGIN_MAP.items()}


@router.get("/plugins")
async def system_plugins():
    plugins = []
    if not PLUGINS_DIR.exists():
        return {"plugins": []}

    for d in sorted(PLUGINS_DIR.iterdir()):
        if not d.is_dir():
            continue
        if d.name.startswith(".") or d.name == "__pycache__":
            continue

        plugin_file = d / "openclaw.plugin.json"
        deploy_file = d / "deploy.sh"
        plugin_info = {}
        if plugin_file.exists():
            try:
                plugin_info = json.loads(plugin_file.read_text())
            except (OSError, json.JSONDecodeError) as e:
                logger.warning("Failed to parse plugin json %s: %s", plugin_file, e)

        # 语言检测
        py_files = len(list(d.glob("*.py"))) + len(list(d.glob("api/**/*.py")))
        js_files = len(list(d.glob("*.js"))) + len(list(d.glob("*.ts")))
        lang = "Python" if py_files > js_files else "JS/TS" if js_files > py_files else "混合"

        # 文件数
        total_files = 0
        for _ in d.glob("**/*"):
            if _.is_file() and "node_modules" not in str(_) and ".venv" not in str(_) and "__pycache__" not in str(_):
                total_files += 1

        # 服务状态
        svc = None
        for svc_name, plugin_name in SERVICE_PLUGIN_MAP.items():
            if d.name == plugin_name:
                svc = _systemd_status(svc_name)
                break

        # 端口检测
        port = plugin_info.get("config", {}).get("port", None)
        if not port:
            for f in list(d.glob("*.py")) + list(d.glob("*.sh")):
                try:
                    for line in f.read_text(errors="replace").split("\n")[:50]:
                        if "port" in line.lower() and ("800" in line or "80" in line or "90" in line):
                            m = re.search(r'port[= ]+(\d{3,5})', line, re.IGNORECASE)
                            if m:
                                port = int(m.group(1))
                                break
                except (OSError, ValueError) as e:
                    logger.debug("Port detection failed for %s: %s", f, e)
                if port: break

        plugins.append({
            "id": d.name,
            "name": plugin_info.get("name", d.name),
            "version": plugin_info.get("version", "-"),
            "description": plugin_info.get("description", ""),
            "language": lang,
            "fileCount": total_files,
            "hasPluginJson": plugin_file.exists(),
            "hasDeployScript": deploy_file.exists(),
            "port": port,
            "service": {
                "name": _PLUGIN_TO_SERVICE.get(d.name),
                **svc
            } if svc else None,
        })

    return {"plugins": plugins, "total": len(plugins)}


@router.get("/services")
async def system_services():
    """所有系统托管服务的实时状态。"""
    services = {}

    # Run ss once and reuse the output for all services
    ss_output = ""
    try:
        r = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=3)
        ss_output = r.stdout
    except (subprocess.TimeoutExpired, OSError) as e:
        logger.warning("Failed to run ss: %s", e)

    for svc_name in SERVICE_PLUGIN_MAP:
        s = _systemd_status(svc_name)
        port = None
        svc_pid = s.get("pid", 0)
        if svc_pid and ss_output:
            for line in ss_output.split("\n"):
                if "users:((" in line and str(svc_pid) in line:
                    m = re.search(r':(\d+)\s', line)
                    if m:
                        port = int(m.group(1))
                        break
        services[svc_name] = {**s, "port": port}
    return {"services": services, "timestamp": datetime.now().isoformat()}


@router.get("/resources")
async def system_resources():
    info = {}
    try:
        load = os.getloadavg()
        info["loadAvg"] = [round(l, 2) for l in load]
    except OSError:
        pass
    try:
        with open("/proc/meminfo") as f:
            mem = {}
            for line in f:
                if "MemTotal" in line: mem["total"] = int(line.split()[1]) // 1024
                elif "MemAvailable" in line: mem["available"] = int(line.split()[1]) // 1024
                if len(mem) == 2: break
        if "total" in mem and "available" in mem:
            mem["used"] = mem["total"] - mem["available"]
            mem["usedPercent"] = round(mem["used"] / mem["total"] * 100, 1)
            info["memory"] = mem
    except (OSError, ValueError, ZeroDivisionError):
        pass
    try:
        s = os.statvfs("/")
        info["disk"] = {
            "totalGb": round(s.f_frsize * s.f_blocks / (1024**3), 1),
            "freeGb": round(s.f_frsize * s.f_bavail / (1024**3), 1),
            "usedPercent": round((1 - s.f_bavail / s.f_blocks) * 100, 1),
        }
    except (OSError, ZeroDivisionError):
        pass
    try:
        r = subprocess.run(["ss", "-tlnp"], capture_output=True, text=True, timeout=3)
        ports = []
        for line in r.stdout.split("\n")[1:]:
            if not line.strip(): continue
            parts = line.split()
            if len(parts) >= 4:
                addr = parts[3]
                if ":" in addr:
                    port = addr.rsplit(":", 1)[-1]
                    if port.isdigit(): ports.append(int(port))
        info["listeningPorts"] = sorted(set(ports))
    except (subprocess.TimeoutExpired, OSError):
        pass
    try:
        with open("/proc/uptime") as f:
            u = float(f.read().split()[0])
            info["uptimeSec"] = int(u)
            info["uptime"] = f"{int(u // 86400)}d {int((u % 86400) // 3600)}h"
    except (OSError, ValueError, IndexError):
        pass
    try:
        r = subprocess.run(["ps", "-e", "--no-headers"], capture_output=True, text=True, timeout=3)
        info["processCount"] = len(r.stdout.strip().split("\n")) if r.stdout.strip() else 0
    except (subprocess.TimeoutExpired, OSError):
        pass
    info["timestamp"] = datetime.now().isoformat()
    return info
