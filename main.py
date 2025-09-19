#!/usr/bin/env python3
"""
linux_server_monitor.py

Monitors CPU, memory and specified disks. Optionally polls MySQL replication status.
Publishes states to MQTT using ha-mqtt-discoverable so Home Assistant auto-discovers sensors.

All settings are read from environment variables so the script can run in Docker.

Dependencies:
    pip install psutil ha-mqtt-discoverable pymysql docker

Environment variables (examples):
    DEVICE_NAME=my-server
    POLL_INTERVAL=10

    # MQTT (required)
    MQTT_HOST=mqtt.example.local
    MQTT_PORT=1883
    MQTT_USERNAME=user
    MQTT_PASSWORD=pass
    MQTT_CLIENT_ID=server-monitor-01
    MQTT_PREFIX=homeassistant

    # Disks: comma-separated list of mount points OR device names (e.g. '/', '/var', 'sda1')
    DISKS=/, /var

    # Services: comma-separated list of systemd service names (e.g. 'nginx, ssh, docker')
    SERVICES=nginx, docker

    # Docker containers: comma-separated list of container names (e.g. 'homeassistant, nodered')
    DOCKER_CONTAINERS=homeassistant, nodered

    # MySQL (optional)
    MYSQL_HOST=127.0.0.1
    MYSQL_PORT=3306
    MYSQL_USER=replica_user
    MYSQL_PASSWORD=secret

Run:
    python linux_server_monitor.py

"""

import os
import time
import logging
import socket
import signal
import subprocess
from typing import List, Dict, Optional

try:
    import psutil
except Exception as e:
    raise SystemExit("psutil is required. Install with: pip install psutil")

try:
    from ha_mqtt_discoverable import Settings, DeviceInfo
    from ha_mqtt_discoverable.sensors import Sensor, SensorInfo, BinarySensor, BinarySensorInfo
except Exception as e:
    raise SystemExit("ha-mqtt-discoverable is required. Install with: pip install ha-mqtt-discoverable")

# MySQL optional
try:
    import pymysql
except Exception:
    pymysql = None

# Docker optional
try:
    import docker
except Exception:
    docker = None


LOG = logging.getLogger("linux_server_monitor")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

# ---------- Settings from environment ----------
ENV = os.environ

DEVICE_NAME = ENV.get("DEVICE_NAME") or socket.gethostname()
POLL_INTERVAL = int(ENV.get("POLL_INTERVAL", "10"))

# MQTT (required)
MQTT_HOST = ENV.get("MQTT_HOST")
MQTT_PORT = int(ENV.get("MQTT_PORT", "1883"))
MQTT_USERNAME = ENV.get("MQTT_USERNAME")
MQTT_PASSWORD = ENV.get("MQTT_PASSWORD")
MQTT_CLIENT_ID = ENV.get("MQTT_CLIENT_ID", None)
MQTT_PREFIX = ENV.get("MQTT_PREFIX")  # optional - ha-mqtt-discoverable will use default if not provided

if not MQTT_HOST:
    raise SystemExit("MQTT_HOST environment variable is required")

# Disks to monitor. Comma-separated. Accept mount-points or device names.
DISKS_RAW = ENV.get("DISKS", "")
DISKS_LIST = [d.strip() for d in DISKS_RAW.split(",") if d.strip()] if DISKS_RAW else []

# Services to monitor. Comma-separated.
SERVICES_RAW = ENV.get("SERVICES", "")
SERVICES_LIST = [s.strip() for s in SERVICES_RAW.split(",") if s.strip()] if SERVICES_RAW else []

# Docker containers to monitor. Comma-separated.
DOCKER_CONTAINERS_RAW = ENV.get("DOCKER_CONTAINERS", "")
DOCKER_CONTAINERS_LIST = [c.strip() for c in DOCKER_CONTAINERS_RAW.split(",") if c.strip()] if DOCKER_CONTAINERS_RAW else []

# Sensor enable/disable flags (default: enabled)
DISABLE_CPU_SENSOR = ENV.get("DISABLE_CPU_SENSOR", "0").lower() in ("1", "true", "yes")
DISABLE_MEMORY_SENSOR = ENV.get("DISABLE_MEMORY_SENSOR", "0").lower() in ("1", "true", "yes")
DISABLE_DISK_SENSOR = ENV.get("DISABLE_DISK_SENSOR", "0").lower() in ("1", "true", "yes")

# Thresholds for warnings (can be set via environment variables)
CPU_WARN_THRESHOLD = float(ENV.get("CPU_WARN_THRESHOLD", "90"))  # percent
MEMORY_WARN_THRESHOLD = float(ENV.get("MEMORY_WARN_THRESHOLD", "90"))  # percent
DISK_WARN_THRESHOLD = float(ENV.get("DISK_WARN_THRESHOLD", "90"))  # percent
MYSQL_LAG_WARN_THRESHOLD = int(ENV.get("MYSQL_LAG_WARN_THRESHOLD", "60"))  # seconds

# MySQL optional
MYSQL_HOST = ENV.get("MYSQL_HOST")
MYSQL_PORT = int(ENV.get("MYSQL_PORT", "3306"))
MYSQL_USER = ENV.get("MYSQL_USER")
MYSQL_PASSWORD = ENV.get("MYSQL_PASSWORD")

# ---------- Utility functions ----------

def resolve_disk_mounts(requested: List[str]) -> List[Dict[str, str]]:
    """Return list of dicts with keys: name, mount_point.
    requested items may be mount points (starting with '/') or device names (eg 'sda1').
    """
    partitions = psutil.disk_partitions(all=False)
    resolved = []
    for item in requested:
        if item.startswith("/"):
            # treat as mount point
            for p in partitions:
                if p.mountpoint == item:
                    resolved.append({"name": os.path.basename(item.rstrip('/')) or item.replace('/', '_'), "mount": p.mountpoint})
                    break
            else:
                LOG.warning("Requested mount '%s' not found among partitions. Skipping.", item)
        else:
            # treat as device name substring
            matched = False
            for p in partitions:
                if item in p.device or p.device.endswith(item):
                    resolved.append({"name": item, "mount": p.mountpoint})
                    matched = True
                    break
            if not matched:
                LOG.warning("Requested disk device '%s' not found among partitions. Skipping.", item)
    return resolved


def mysql_seconds_behind_master() -> Optional[int]:
    """Return seconds behind master for a replica or None on error.
    Tries common statements. Requires pymysql and credentials provided.
    """
    if not pymysql:
        LOG.debug("pymysql not installed; skipping MySQL check")
        return None
    if not (MYSQL_HOST and MYSQL_USER and MYSQL_PASSWORD):
        LOG.debug("MySQL credentials not provided; skipping MySQL check")
        return None
    try:
        conn = pymysql.connect(host=MYSQL_HOST, port=MYSQL_PORT, user=MYSQL_USER, password=MYSQL_PASSWORD, connect_timeout=5)
        with conn.cursor(pymysql.cursors.DictCursor) as cur:
            # Try SHOW SLAVE STATUS (MySQL) first
            for q in ("SHOW SLAVE STATUS", "SHOW REPLICA STATUS"):
                try:
                    cur.execute(q)
                except Exception:
                    continue
                row = cur.fetchone()
                if not row:
                    continue
                # Try common field names
                for field in ("Seconds_Behind_Master", "Seconds_Behind_Source", "seconds_behind_master"):
                    if field in row and row[field] is not None:
                        # return integer or None
                        try:
                            return int(row[field]) if row[field] != 'NULL' else None
                        except Exception:
                            return None
                # fallback: try to find any column that contains 'seconds' in name
                for k, v in row.items():
                    if "second" in k.lower():
                        try:
                            return int(v)
                        except Exception:
                            return None
        conn.close()
    except Exception as e:
        LOG.warning("MySQL check failed: %s", e)
        return None
    return None

def is_service_running(service_name: str) -> bool:
    """Check if a service is running by searching for its process name using psutil."""
    try:
        for proc in psutil.process_iter(['name', 'cmdline']):
            # Check if the service name matches the process name or appears in the command line
            if service_name in proc.info['name'] or \
               (proc.info['cmdline'] and any(service_name in arg for arg in proc.info['cmdline'])):
                return True
        return False
    except Exception as e:
        LOG.error("Error checking service %s: %s", service_name, e)
        return False


def is_container_running(docker_client, container_name: str) -> bool:
    """Check if a docker container is running."""
    if not docker_client:
        return False
    try:
        container = docker_client.containers.get(container_name)
        return container.status == "running"
    except docker.errors.NotFound:
        LOG.warning("Container '%s' not found.", container_name)
        return False
    except Exception as e:
        # This can happen if the docker daemon stops
        LOG.error("Error checking container %s: %s", container_name, e)
        return False

# ---------- Setup MQTT / HA discovery sensors ----------

def make_mqtt_settings():
    kwargs = {"host": MQTT_HOST, "port": MQTT_PORT}
    if MQTT_USERNAME:
        kwargs["username"] = MQTT_USERNAME
    if MQTT_PASSWORD:
        kwargs["password"] = MQTT_PASSWORD
    if MQTT_CLIENT_ID:
        kwargs["client_id"] = MQTT_CLIENT_ID
    # Some versions of the library accept a prefix parameter. Only pass if provided.
    if MQTT_PREFIX:
        kwargs["prefix"] = MQTT_PREFIX
    return Settings.MQTT(**kwargs)


def create_device_info():
    # Use hostname as identifier to help Home Assistant group entities per-device
    identifiers = ENV.get("DEVICE_IDENTIFIERS") or socket.gethostname()
    return DeviceInfo(name=DEVICE_NAME, identifiers=identifiers)


def create_sensors(device_info, disk_mounts):
    mqtt_settings = make_mqtt_settings()
    sensors = {}

    # CPU usage sensor
    if not DISABLE_CPU_SENSOR:
        cpu_info = SensorInfo(name=f"{DEVICE_NAME} CPU %", unit_of_measurement="%", unique_id=f"{DEVICE_NAME}_cpu_percent", device=device_info)
        cpu_settings = Settings(mqtt=mqtt_settings, entity=cpu_info)
        sensors["cpu_percent"] = Sensor(cpu_settings)

        # CPU warning binary sensor
        cpu_warn_info = BinarySensorInfo(
            name=f"{DEVICE_NAME} CPU Warning",
            unique_id=f"{DEVICE_NAME}_cpu_warning",
            device=device_info,
            device_class="problem",  # Home Assistant docs: 'problem' for warning/alert
            entity_category="diagnostic",  # Home Assistant docs: 'diagnostic' for health/monitoring
            icon="mdi:alert"
        )
        cpu_warn_settings = Settings(mqtt=mqtt_settings, entity=cpu_warn_info)
        sensors["cpu_warning"] = BinarySensor(cpu_warn_settings)

    # Memory usage sensor
    if not DISABLE_MEMORY_SENSOR:
        mem_info = SensorInfo(name=f"{DEVICE_NAME} Memory %", unit_of_measurement="%", unique_id=f"{DEVICE_NAME}_memory_percent", device=device_info)
        mem_settings = Settings(mqtt=mqtt_settings, entity=mem_info)
        sensors["memory_percent"] = Sensor(mem_settings)

        # Memory warning binary sensor
        mem_warn_info = BinarySensorInfo(
            name=f"{DEVICE_NAME} Memory Warning",
            unique_id=f"{DEVICE_NAME}_memory_warning",
            device=device_info,
            device_class="problem",
            entity_category="diagnostic",
            icon="mdi:alert"
        )
        mem_warn_settings = Settings(mqtt=mqtt_settings, entity=mem_warn_info)
        sensors["memory_warning"] = BinarySensor(mem_warn_settings)

    # Disk sensors
    if not DISABLE_DISK_SENSOR:
        for d in disk_mounts:
            safe_name = d["name"].replace("/", "_")
            key = f"disk_{safe_name}_percent"
            info = SensorInfo(name=f"{DEVICE_NAME} Disk {d['name']} %", unit_of_measurement="%", unique_id=f"{DEVICE_NAME}_disk_{safe_name}_percent", device=device_info)
            settings = Settings(mqtt=mqtt_settings, entity=info)
            sensors[key] = {"sensor": Sensor(settings), "mount": d["mount"], "name": d["name"]}

            # Disk warning binary sensor
            warn_key = f"disk_{safe_name}_warning"
            warn_info = BinarySensorInfo(
                name=f"{DEVICE_NAME} Disk {d['name']} Warning",
                unique_id=f"{DEVICE_NAME}_disk_{safe_name}_warning",
                device=device_info,
                device_class="problem",
                entity_category="diagnostic",
                icon="mdi:alert"
            )
            warn_settings = Settings(mqtt=mqtt_settings, entity=warn_info)
            sensors[warn_key] = {"sensor": BinarySensor(warn_settings), "mount": d["mount"], "name": d["name"]}

    # MySQL replication sensor
    if MYSQL_HOST and MYSQL_USER and MYSQL_PASSWORD and pymysql:
        mysql_info = SensorInfo(name=f"{DEVICE_NAME} MySQL Replica Lag (s)", unit_of_measurement="s", unique_id=f"{DEVICE_NAME}_mysql_seconds_behind_master", device=device_info)
        mysql_settings = Settings(mqtt=mqtt_settings, entity=mysql_info)
        sensors["mysql_seconds_behind_master"] = Sensor(mysql_settings)

        # MySQL warning binary sensor
        mysql_warn_info = BinarySensorInfo(
            name=f"{DEVICE_NAME} MySQL Replica Lag Warning",
            unique_id=f"{DEVICE_NAME}_mysql_replication_warning",
            device=device_info,
            device_class="problem",
            entity_category="diagnostic",
            icon="mdi:alert"
        )
        mysql_warn_settings = Settings(mqtt=mqtt_settings, entity=mysql_warn_info)
        sensors["mysql_replication_warning"] = BinarySensor(mysql_warn_settings)
    else:
        LOG.info("MySQL replication monitoring disabled (no credentials or pymysql) or not requested")

    # Service status sensors
    for service in SERVICES_LIST:
        key = f"service_{service}"
        info = BinarySensorInfo(
            name=f"{DEVICE_NAME} Service {service}",
            unique_id=f"{DEVICE_NAME}_service_{service}_status",
            device=device_info,
            device_class="running",
            entity_category="diagnostic",
            icon="mdi:cog"
        )
        settings = Settings(mqtt=mqtt_settings, entity=info)
        sensors[key] = {"sensor": BinarySensor(settings), "name": service}

    # Docker container status sensors
    if DOCKER_CONTAINERS_LIST:
        if not docker:
            LOG.warning("Docker monitoring disabled: `docker` library not installed. `pip install docker`")
        else:
            for container in DOCKER_CONTAINERS_LIST:
                safe_name = container.replace("-", "_")
                key = f"container_{safe_name}"
                info = BinarySensorInfo(
                    name=f"{DEVICE_NAME} Container {container}",
                    unique_id=f"{DEVICE_NAME}_container_{safe_name}_status",
                    device=device_info,
                    device_class="running",
                    entity_category="diagnostic",
                    icon="mdi:docker"
                )
                settings = Settings(mqtt=mqtt_settings, entity=info)
                sensors[key] = {"sensor": BinarySensor(settings), "name": container}

    return sensors

# ---------- Main loop ----------

stop_requested = False

def handle_signal(sig, frame):
    global stop_requested
    LOG.info("Signal received, exiting")
    stop_requested = True

signal.signal(signal.SIGINT, handle_signal)
signal.signal(signal.SIGTERM, handle_signal)


def main():
    disk_mounts = resolve_disk_mounts(DISKS_LIST)
    device_info = create_device_info()
    sensors = create_sensors(device_info, disk_mounts)

    LOG.info("Monitoring %d disks: %s", len(disk_mounts), ", ".join(d["mount"] for d in disk_mounts))
    if SERVICES_LIST:
        LOG.info("Monitoring %d services: %s", len(SERVICES_LIST), ", ".join(SERVICES_LIST))
    if DOCKER_CONTAINERS_LIST and docker:
        LOG.info("Monitoring %d containers: %s", len(DOCKER_CONTAINERS_LIST), ", ".join(DOCKER_CONTAINERS_LIST))


    # Initialize Docker client if needed
    docker_client = None
    if DOCKER_CONTAINERS_LIST and docker:
        try:
            docker_client = docker.from_env(timeout=5)
            docker_client.ping() # test connection
        except Exception as e:
            LOG.warning("Could not connect to Docker daemon, container monitoring will be skipped: %s", e)
            docker_client = None



    def publish_all():
        # CPU
        if not DISABLE_CPU_SENSOR:
            try:
                cpu = psutil.cpu_percent(interval=1)
                cpu_val = round(cpu, 1)
                sensors["cpu_percent"].set_state(cpu_val)
                sensors["cpu_warning"].update_state(cpu_val >= CPU_WARN_THRESHOLD)
            except Exception as e:
                LOG.warning("Failed to read CPU: %s", e)

        # Memory
        if not DISABLE_MEMORY_SENSOR:
            try:
                mem = psutil.virtual_memory().percent
                mem_val = round(mem, 1)
                sensors["memory_percent"].set_state(mem_val)
                sensors["memory_warning"].update_state(mem_val >= MEMORY_WARN_THRESHOLD)
            except Exception as e:
                LOG.warning("Failed to read memory: %s", e)

        # Disks, Services, Containers
        for key, info in list(sensors.items()):
            if not isinstance(info, dict) or "sensor" not in info:
                continue

            # Disk usage
            if key.startswith("disk_") and key.endswith("_percent"):
                if not DISABLE_DISK_SENSOR:
                    try:
                        du = psutil.disk_usage(info["mount"])
                        pct = round(du.percent, 1)
                        info["sensor"].set_state(pct)
                        # Set warning state for this disk
                        warn_key = key.replace("_percent", "_warning")
                        if warn_key in sensors:
                            sensors[warn_key]["sensor"].update_state(pct >= DISK_WARN_THRESHOLD)
                    except Exception as e:
                        LOG.warning("Failed to read disk %s (%s): %s", info.get("name"), info.get("mount"), e)
                continue

            # Service status
            elif key.startswith("service_"):
                try:
                    running = is_service_running(info["name"])
                    info["sensor"].update_state(running)
                except Exception as e:
                    LOG.warning("Failed to check service %s: %s", info.get("name"), e)

            # Container status
            elif key.startswith("container_"):
                try:
                    running = is_container_running(docker_client, info["name"])
                    info["sensor"].update_state(running)
                except Exception as e:
                    LOG.warning("Failed to check container %s: %s", info.get("name"), e)


        # MySQL
        if "mysql_seconds_behind_master" in sensors:
            try:
                secs = mysql_seconds_behind_master()
                # set to None -> unavailable for HA
                sensors["mysql_seconds_behind_master"].set_state(secs if secs is not None else "unavailable")
                # Set warning state for MySQL replication lag
                if "mysql_replication_warning" in sensors:
                    sensors["mysql_replication_warning"].update_state(secs is not None and secs >= MYSQL_LAG_WARN_THRESHOLD)
            except Exception as e:
                LOG.warning("Failed to query MySQL replication: %s", e)

    # initial
    publish_all()

    while not stop_requested:
        time.sleep(POLL_INTERVAL)
        publish_all()

    LOG.info("Stopped")


if __name__ == "__main__":
    main()