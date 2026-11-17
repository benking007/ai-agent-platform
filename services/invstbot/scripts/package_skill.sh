#!/bin/sh
# 打包 myfund 自有技能（skills/<name>）为 zip 并发布到下载目录。
#
# 用法：
#   scripts/package_skill.sh                 # 默认 myfund-watch
#   scripts/package_skill.sh myfund-watch
#   MYFUND_DOWNLOADS_DIR=/tmp/out scripts/package_skill.sh myfund-watch
#
# 说明：系统未安装 zip 命令，统一用 Python zipfile 打包；
# 旧包先备份为 <name>.zip.bak-<时间戳>，便于一条 cp 回滚。
set -eu

name="${1:-myfund-watch}"
svc_dir="$(cd "$(dirname "$0")/.." && pwd)"
src="$svc_dir/skills/$name"
dest_dir="${MYFUND_DOWNLOADS_DIR:-/var/www/downloads}"
dest="$dest_dir/$name.zip"
stamp="$(date +%Y%m%d-%H%M%S)"

if [ ! -d "$src" ]; then
  echo "未找到技能目录：$src" >&2
  exit 1
fi

find "$src" -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
mkdir -p "$dest_dir"
if [ -f "$dest" ]; then
  cp -a "$dest" "$dest.bak-$stamp"
  echo "旧包已备份：$dest.bak-$stamp"
fi

python3 - "$src" "$dest" "$name" <<'PY'
import hashlib
import pathlib
import sys
import zipfile

src, dest, name = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3]
root = src.parent
out = pathlib.Path("/tmp") / f"{name}.zip"
if out.exists():
    out.unlink()
with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
    for path in sorted(src.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            z.write(path, path.relative_to(root).as_posix())
    names = z.namelist()
dest.write_bytes(out.read_bytes())
digest = hashlib.sha256(dest.read_bytes()).hexdigest()
print(f"已发布：{dest}")
print(f"大小：{dest.stat().st_size} 字节")
print(f"sha256：{digest}")
print("包内容：")
for entry in names:
    print(f"  {entry}")
PY
