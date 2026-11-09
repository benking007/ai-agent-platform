#!/usr/bin/env bash
# 启动一次性 MySQL 8 容器，服务端参数对齐生产 TDSQL MySQL 8.0.30（腾讯云 MySQL 8.0 默认值）。
# GitHub Actions 的 services 不能给 mysqld 传参数，也起不了 socket-only 实例，所以用 docker run。
#
# 用法:
#   start-mysql8.sh tcp    <container> <port> <database> <user> <password>
#   start-mysql8.sh socket <container> <host_dir> <socket_file>
#
# tcp:    root 密码为 root；<user>@'%' 拥有 <database> 全部权限（与 MariaDB job 一致）。
# socket: --skip-networking，root@localhost 空密码，socket 落在宿主机 <host_dir>/<socket_file>，
#         供 myfund 只认 socket-only 一次性实例的 opt-in 测试使用。
set -euo pipefail

IMAGE="${MYSQL8_IMAGE:-mysql:8.0.30}"
SERVER_ARGS=(
  --sql-mode=ONLY_FULL_GROUP_BY,STRICT_TRANS_TABLES,NO_ZERO_IN_DATE,NO_ZERO_DATE,ERROR_FOR_DIVISION_BY_ZERO,NO_ENGINE_SUBSTITUTION
  --character-set-server=utf8mb4
  --transaction-isolation=REPEATABLE-READ
  --default-time-zone=+08:00
  --explicit-defaults-for-timestamp=ON
  --lower-case-table-names=0
  --mysqlx=OFF
)

wait_ready() {
  local name="$1"; shift
  for _ in $(seq 1 90); do
    if ! docker ps --format '{{.Names}}' | grep -qx "$name"; then
      docker logs "$name" 2>&1 | tail -40
      echo "FAIL: container $name exited" >&2
      return 1
    fi
    # 入口脚本先起一个初始化用的临时 mysqld；必须等它退出后正式实例再就绪。
    if docker logs "$name" 2>&1 | grep -q "MySQL init process done" \
        && docker exec "$name" mysqladmin ping --silent "$@" >/dev/null 2>&1; then
      return 0
    fi
    sleep 2
  done
  docker logs "$name" 2>&1 | tail -40
  echo "FAIL: $name not ready after 180s" >&2
  return 1
}

mode="${1:?mode: tcp|socket}"
case "$mode" in
  tcp)
    name="$2" port="$3" database="$4" user="$5" password="$6"
    docker run -d --name "$name" -p "127.0.0.1:${port}:3306" \
      -e MYSQL_ROOT_PASSWORD=root \
      -e MYSQL_DATABASE="$database" \
      -e MYSQL_USER="$user" \
      -e MYSQL_PASSWORD="$password" \
      "$IMAGE" "${SERVER_ARGS[@]}" >/dev/null
    wait_ready "$name" -h127.0.0.1 -uroot -proot
    docker exec "$name" mysql -uroot -proot -N -e \
      "SELECT CONCAT_WS(' | ', VERSION(), @@sql_mode, @@character_set_server, @@collation_server,
              @@transaction_isolation, @@time_zone, @@default_authentication_plugin)" 2>/dev/null
    ;;
  socket)
    name="$2" host_dir="$3" socket_file="$4"
    sudo mkdir -p "$(dirname "$host_dir")"
    sudo chmod 1777 "$(dirname "$host_dir")"
    mkdir -p "$host_dir"
    chmod 777 "$host_dir"
    docker run -d --name "$name" -v "${host_dir}:/sock" \
      -e MYSQL_ALLOW_EMPTY_PASSWORD=yes \
      "$IMAGE" "${SERVER_ARGS[@]}" --skip-networking --socket="/sock/${socket_file}" >/dev/null
    wait_ready "$name" --socket="/sock/${socket_file}" -uroot
    docker exec "$name" mysql --socket="/sock/${socket_file}" -uroot -N -e \
      "SELECT CONCAT_WS(' | ', VERSION(), @@skip_networking, @@sql_mode)"
    ;;
  *)
    echo "unknown mode: $mode" >&2
    exit 2
    ;;
esac
