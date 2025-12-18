#!/bin/bash
# arXiv Monitor WebUI 启动脚本
# 使用方法: ./start_webui.sh [start|stop|restart|status]
# 支持平台: macOS, Linux

cd "$(dirname "$0")"

PIDFILE="./data/webui.pid"
LOGFILE="./logs/webui.log"
PORT=8907

# 确保目录存在
mkdir -p ./data ./logs

# 获取当前运行的 WebUI 进程 PID
get_pid() {
    if [ -f "$PIDFILE" ]; then
        PID=$(cat "$PIDFILE")
        if ps -p "$PID" > /dev/null 2>&1; then
            echo "$PID"
            return
        fi
    fi
    # 通过端口查找
    lsof -ti:$PORT 2>/dev/null | head -1
}

start() {
    PID=$(get_pid)
    if [ -n "$PID" ]; then
        echo "WebUI 已在运行 (PID: $PID)"
        echo "访问地址: http://localhost:$PORT"
        return 1
    fi

    echo "启动 WebUI..."
    nohup uv run arxiv-monitor-web > "$LOGFILE" 2>&1 &
    NEW_PID=$!
    echo $NEW_PID > "$PIDFILE"

    # 等待启动
    sleep 3

    if ps -p $NEW_PID > /dev/null 2>&1; then
        echo "WebUI 启动成功 (PID: $NEW_PID)"
        echo "访问地址: http://localhost:$PORT"
        echo "日志文件: $LOGFILE"
        echo ""
        echo "提示: 所有任务配置保存在数据库中，重启后自动恢复"
    else
        echo "WebUI 启动失败，请查看日志: $LOGFILE"
        tail -20 "$LOGFILE"
        return 1
    fi
}

stop() {
    # 杀死所有占用端口的进程
    PIDS=$(lsof -ti:$PORT 2>/dev/null)
    if [ -z "$PIDS" ]; then
        echo "WebUI 未在运行"
        rm -f "$PIDFILE"
        return 0
    fi

    echo "停止 WebUI..."
    for PID in $PIDS; do
        echo "  停止进程 $PID"
        kill "$PID" 2>/dev/null
    done
    sleep 2

    # 如果还有进程，强制杀死
    PIDS=$(lsof -ti:$PORT 2>/dev/null)
    if [ -n "$PIDS" ]; then
        for PID in $PIDS; do
            kill -9 "$PID" 2>/dev/null
        done
        sleep 1
    fi

    rm -f "$PIDFILE"
    echo "WebUI 已停止"
}

restart() {
    echo "重启 WebUI..."
    stop
    sleep 1
    start
}

status() {
    PID=$(get_pid)
    if [ -n "$PID" ]; then
        echo "WebUI 运行中 (PID: $PID)"
        echo "访问地址: http://localhost:$PORT"
        echo ""
        # 显示最近日志
        if [ -f "$LOGFILE" ]; then
            echo "最近日志:"
            tail -5 "$LOGFILE"
        fi
    else
        echo "WebUI 未在运行"
    fi
}

logs() {
    if [ -f "$LOGFILE" ]; then
        tail -f "$LOGFILE"
    else
        echo "日志文件不存在: $LOGFILE"
    fi
}

case "${1:-start}" in
    start)
        start
        ;;
    stop)
        stop
        ;;
    restart)
        restart
        ;;
    status)
        status
        ;;
    logs)
        logs
        ;;
    *)
        echo "用法: $0 {start|stop|restart|status|logs}"
        echo ""
        echo "  start   - 启动 WebUI (默认)"
        echo "  stop    - 停止 WebUI"
        echo "  restart - 重启 WebUI"
        echo "  status  - 查看运行状态"
        echo "  logs    - 查看实时日志"
        exit 1
        ;;
esac
