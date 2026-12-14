#!/bin/bash
# Knowledge Ember offline launcher for macOS and Ubuntu.
set -u

bundle=$(cd "$(dirname "$0")" && pwd -P) || exit 1
system=$(uname -s)
arch=$(uname -m)
server_pid=
work_dir=
temp_root=
runtime=
port=

open_target() {
    case "$system" in
        Darwin) open "$1" ;;
        Linux)
            if command -v xdg-open >/dev/null 2>&1; then
                xdg-open "$1"
            elif command -v gio >/dev/null 2>&1; then
                gio open "$1"
            else
                return 1
            fi
            ;;
        *) return 1 ;;
    esac
}

stop_server() {
    [ -n "$server_pid" ] || return 0
    if kill -0 "$server_pid" 2>/dev/null; then
        kill "$server_pid" 2>/dev/null || :
        for second in 1 2 3; do
            kill -0 "$server_pid" 2>/dev/null || break
            sleep 1
        done
        kill -KILL "$server_pid" 2>/dev/null || :
    fi
    wait "$server_pid" 2>/dev/null || :
    server_pid=
}

cleanup() {
    stop_server
    [ -n "$temp_root" ] || return 0
    case "$work_dir" in
        "$temp_root"/ke.????????) rm -rf -- "$work_dir" ;;
    esac
}

fail() {
    printf '\n启动 KE 失败。%s\n' "$1" >&2
    if [ -n "$work_dir" ] && [ -s "$work_dir/server.log" ]; then
        printf '\n运行器诊断：\n' >&2
        tail -n 12 "$work_dir/server.log" >&2
    fi
    if [ -f "$bundle/guide.html" ]; then
        printf '应急资料可独立打开：%s\n' "$bundle/guide.html" >&2
        open_target "$bundle/guide.html" >/dev/null 2>&1 || :
    fi
    if [ -t 0 ]; then
        printf '按回车键关闭。\n' >&2
        read -r unused || :
    fi
    exit 1
}

trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

mode=auto
model_choice=
while [ "$#" -gt 0 ]; do
    case "$1" in
        --cpu) mode=cpu ;;
        --model)
            shift
            case "${1-}" in
                1.7b|4b|9b|27b) model_choice=$1 ;;
                *) fail '请从 1.7b、4b、9b、27b 中选择模型。' ;;
            esac
            ;;
        *) fail "无法识别的启动选项：$1" ;;
    esac
    shift
done

case "$system/$arch" in
    Darwin/arm64) platform=macos-arm64 ;;
    Darwin/x86_64) platform=macos-x64 ;;
    Linux/aarch64|Linux/arm64) platform=linux-arm64-cpu ;;
    Linux/x86_64) platform=linux-x64-cpu ;;
    *) fail "当前系统或处理器没有对应的离线运行器（$system / $arch）。" ;;
esac

# Extract on a local filesystem so exFAT and noexec media can supply the assets.
source_dir="$bundle/runtimes/$platform"
archive="$source_dir/runtime.tar.gz"
if [ ! -r "$archive" ] && [ ! -f "$source_dir/llama-server" ]; then
    fail "盘内缺少 $platform 运行器。请检查发布包是否复制完整。"
fi
temp_root=$(cd "${TMPDIR:-/tmp}" && pwd -P) || fail '无法访问本机临时目录。'
work_dir=$(mktemp -d "$temp_root/ke.XXXXXXXX") || fail '无法创建临时目录，请检查本机剩余空间。'
mkdir "$work_dir/runtime" || fail '无法创建本地运行器目录。'
if [ -r "$archive" ]; then
    tar -xzf "$archive" -C "$work_dir/runtime" ||
        fail '运行器解包失败，请检查发布包是否复制完整以及本机剩余空间。'
else
    cp -R "$source_dir/." "$work_dir/runtime/" || fail '无法将运行器复制到本机临时目录。'
fi
runtime=$(find "$work_dir/runtime" -name llama-server -print | head -n 1)
[ -n "$runtime" ] && [ -f "$runtime" ] && [ -x "$runtime" ] ||
    fail '未找到可执行的 llama-server，请核对系统版本和运行器归档。'

if [ "$system" = Darwin ]; then
    mem_bytes=$(sysctl -n hw.memsize 2>/dev/null) || mem_bytes=0
    mem_gib=$((mem_bytes / 1073741824))
else
    mem_kib=$(awk '/^MemAvailable:/ {print $2; exit}' /proc/meminfo 2>/dev/null)
    mem_gib=$((${mem_kib:-0} / 1048576))
fi

small="$bundle/models/spark-1.7b.gguf"
standard="$bundle/models/spark-4b.gguf"
medium="$bundle/models/qwen-9b.gguf"
large="$bundle/models/qwen-27b.gguf"
device=cpu
if [ "$platform" = macos-arm64 ] && [ "$mode" = auto ]; then
    device=metal
fi

model=
vision=
case "$model_choice" in
    1.7b) model=$small ;;
    4b) model=$standard ;;
    9b) model=$medium ;;
    27b) model=$large ;;
esac
if [ -n "$model" ] && [ ! -s "$model" ]; then
    fail "盘内缺少所选模型：${model##*/}。"
fi

if [ -z "$model" ]; then
    if [ "$mode" = cpu ]; then
        model=$small
    elif [ "$device" = metal ] && [ "$mem_gib" -ge 16 ] && [ -s "$medium" ]; then
        model=$medium
    elif [ "$mem_gib" -ge 6 ] && [ "$system" = Linux ] && [ -s "$standard" ]; then
        model=$standard
    elif [ "$mem_gib" -ge 12 ] && [ -s "$standard" ]; then
        model=$standard
    else
        model=$small
    fi
fi
[ -s "$model" ] || fail "盘内缺少模型 ${model##*/}。请检查 models 文件夹是否复制完整。"
if [ "$model" = "$medium" ] || [ "$model" = "$large" ]; then
    projector="${model%.gguf}-mmproj.gguf"
    [ ! -s "$projector" ] || vision=$projector
fi

can_curl=false
command -v curl >/dev/null 2>&1 && can_curl=true

start_server() {
    local model_file=$1 backend=$2 vision_file=$3
    local context=4096
    if [ "$model_file" = "$small" ]; then
        context=2048
    fi
    local attempt
    for attempt in 1 2 3; do
        port=$((49152 + RANDOM % 16384))
        if ! $can_curl || ! curl -q --noproxy '*' --silent --max-time 0.3 "http://127.0.0.1:$port/health" >/dev/null; then
            break
        fi
    done
    local args=(--offline --host 127.0.0.1 --port "$port" -m "$model_file" -c "$context" -np 1)
    case "${model_file##*/}" in
        spark-*) args+=(--reasoning off) ;;
    esac
    if [ "$backend" = cpu ]; then
        args+=(-ngl 0)
    fi
    if [ -n "$vision_file" ]; then
        args+=(--mmproj "$vision_file")
    fi

    printf '\n正在从盘内加载 %s（%s）…\n' "${model_file##*/}" "$backend"
    (
        # Avoid inheriting model URLs or server settings from another llama.cpp installation.
        for name in ${!LLAMA_ARG_@}; do
            unset "$name"
        done
        cd "$(dirname "$runtime")" || exit 1
        exec "$runtime" "${args[@]}"
    ) >"$work_dir/server.log" 2>&1 &
    server_pid=$!

    local second
    for ((second=0; second<180; second++)); do
        kill -0 "$server_pid" 2>/dev/null || return 1
        # The child must report this specific address before we open its browser page.
        if grep -Fq "server is listening on http://127.0.0.1:$port" "$work_dir/server.log"; then
            if ! $can_curl || curl -q --noproxy '*' --fail --silent --max-time 1 \
                    "http://127.0.0.1:$port/health" >/dev/null; then
                return 0
            fi
        fi
        sleep 1
    done
    return 1
}

if ! start_server "$model" "$device" "$vision"; then
    stop_server
    if [ "$model" != "$small" ] || [ "$device" != cpu ]; then
        [ -s "$small" ] || fail '所选档位启动失败，且盘内缺少 CPU 保底模型 spark-1.7b.gguf。'
        printf '所选档位启动失败。正在切换到纯 CPU 保底档。\n' >&2
        start_server "$small" cpu '' || fail 'CPU 保底档也未能启动。请检查运行器、模型文件和系统内存。'
    else
        fail 'CPU 保底档未能启动。请检查运行器、模型文件和系统内存。'
    fi
fi

url="http://127.0.0.1:$port/"
printf '\nKE 已就绪。聊天地址：%s\n' "$url"
open_target "$url" >/dev/null 2>&1 || printf '请在浏览器地址栏打开上面的聊天地址。\n'
if [ -t 0 ]; then
    printf '保持这个窗口打开。按回车键或 Ctrl+C 停止助手。\n'
    read -r unused || :
else
    wait "$server_pid" || :
fi
