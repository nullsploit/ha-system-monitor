# Linux System Monitor for Home Assistant

This project provides a lightweight Linux server monitoring tool that publishes system metrics to MQTT, allowing for seamless integration with Home Assistant via MQTT Discovery. It is designed to run as a standalone script or in a Docker container, making it easy to deploy on any Linux server.

## Features

- Monitors CPU, memory, and disk usage
- Monitors specified systemd services
- Monitors specified Docker containers
- Optionally monitors MySQL replication lag
- Publishes all states to MQTT using [ha-mqtt-discoverable](https://github.com/danielperna84/ha-mqtt-discoverable)
- Home Assistant auto-discovers all sensors and binary sensors
- Highly configurable via environment variables
- Can be run natively or in Docker
- Sensors can be individually disabled via environment variables

## Requirements

- Python 3.7+
- MQTT broker (e.g., Mosquitto)
- Home Assistant (for auto-discovery)
- Python dependencies (see `requirements.txt`):
  - psutil
  - ha-mqtt-discoverable
  - pymysql (optional, for MySQL monitoring)
  - docker (optional, for Docker container monitoring)

## Environment Variables

| Variable                | Description                                                      | Example                        |
|------------------------ |------------------------------------------------------------------|--------------------------------|
| DEVICE_NAME             | Name of the device (default: hostname)                            | my-server                      |
| DEVICE_IDENTIFIERS      | Name of the device (default: hostname)                            | my-server                      |
| POLL_INTERVAL           | Polling interval in seconds (default: 10)                         | 10                             |
| MQTT_HOST               | MQTT broker host (required)                                       | mqtt.example.local             |
| MQTT_PORT               | MQTT broker port (default: 1883)                                  | 1883                           |
| MQTT_USERNAME           | MQTT username                                                     | user                           |
| MQTT_PASSWORD           | MQTT password                                                     | pass                           |
| MQTT_CLIENT_ID          | MQTT client ID (optional)                                         | server-monitor-01              |
| MQTT_PREFIX             | MQTT topic prefix (optional)                                      | homeassistant                  |
| DISKS                   | Comma-separated list of mount points or device names              | /, /var, sda1                  |
| SERVICES                | Comma-separated list of systemd service names                     | nginx, docker                  |
| DOCKER_CONTAINERS       | Comma-separated list of Docker container names                    | homeassistant, nodered         |
| MYSQL_HOST              | MySQL host (optional)                                             | 127.0.0.1                      |
| MYSQL_PORT              | MySQL port (default: 3306)                                        | 3306                           |
| MYSQL_USER              | MySQL user (optional)                                             | replica_user                   |
| MYSQL_PASSWORD          | MySQL password (optional)                                         | secret                         |
| DISABLE_CPU_SENSOR      | Disable CPU sensors (0/1, true/false/yes)                        | 1                              |
| DISABLE_MEMORY_SENSOR   | Disable memory sensors (0/1, true/false/yes)                     | 1                              |
| DISABLE_DISK_SENSOR     | Disable disk sensors (0/1, true/false/yes)                       | 1                              |
| DISABLE_UPTIME_SENSOR   | Disable uptime sensor (0/1, true/false/yes)                      | 1                              |
| CPU_WARN_THRESHOLD      | CPU usage warning threshold (%) (default: 90)                     | 90                             |
| MEMORY_WARN_THRESHOLD   | Memory usage warning threshold (%) (default: 90)                  | 90                             |
| DISK_WARN_THRESHOLD     | Disk usage warning threshold (%) (default: 90)                    | 90                             |
| MYSQL_LAG_WARN_THRESHOLD| MySQL replication lag warning threshold (seconds, default: 60)    | 60                             |

## Usage

### Native Python

1. Install dependencies:

    ```bash
    pip install -r requirements.txt
    ```

2. Set environment variables as needed (see above).

3. Run the script:

    ```bash
    python main.py
    ```

### Docker Compose Example

Below is an example `docker-compose.yml` for running the system monitor:

```yaml
services:
  system-monitor:
    image: system-monitor:latest
    container_name: system-monitor
    restart: unless-stopped
    environment:
      - DEVICE_NAME=my-server
      - POLL_INTERVAL=10
      - MQTT_HOST=mqtt.example.local
      - MQTT_PORT=1883
      - MQTT_USERNAME=user
      - MQTT_PASSWORD=pass
      - MQTT_PREFIX=homeassistant
      - DISKS=/main
      - SERVICES=nginx, docker
      - DOCKER_CONTAINERS=homeassistant, nodered
      # Uncomment for MySQL monitoring
      # - MYSQL_HOST=127.0.0.1
      # - MYSQL_PORT=3306
      # - MYSQL_USER=replica_user
      # - MYSQL_PASSWORD=secret
      # Disable sensors if needed
      # - DISABLE_CPU_SENSOR=1
      # - DISABLE_MEMORY_SENSOR=1
      # - DISABLE_DISK_SENSOR=1
      # - DISABLE_UPTIME_SENSOR=1
    volumes:
      - /:/main:ro
      - /var/run/docker.sock:/var/run/docker.sock:ro # DOCKER MONITORING
      - /run/systemd/system:/run/systemd/system:ro # SERVICE MONITORING
      - /var/run/dbus/system_bus_socket:/var/run/dbus/system_bus_socket:ro # SERVICE MONITORING
```
**Building image:**
```bash
docker build -t system-monitor:latest .
```

**Running the container:**
```bash
docker compose up -d
``` 


**Note:**
- The container must have access to the host's root filesystem (`/:/main:ro`) for disk and service monitoring.
- Mount the Docker socket for container monitoring.
- Adjust environment variables as needed for your setup.

## Home Assistant Integration

All sensors and binary sensors are auto-discovered by Home Assistant if MQTT Discovery is enabled. Entities will appear under the device name you specify.

## Disabling Sensors

You can disable CPU, memory, or disk sensors by setting the following environment variables:

- `DISABLE_CPU_SENSOR=1`
- `DISABLE_MEMORY_SENSOR=1`
- `DISABLE_DISK_SENSOR=1`

Accepted values: `1`, `true`, or `yes` (case-insensitive).

## License

MIT License

## Author

Julien
