#!/usr/bin/env bash

# ==============================================================================
# Панель управления ботом «Тайный Санта»
# Использование:
#   ./manage.sh            - интерактивное меню
#   ./manage.sh status     - статус бота
#   ./manage.sh start      - запуск бота
#   ./manage.sh stop       - остановка бота
#   ./manage.sh restart    - перезапуск бота
#   ./manage.sh logs       - просмотр логов
#   ./manage.sh backup     - создать бэкап БД
#   ./manage.sh restore    - восстановить БД из бэкапа
#   ./manage.sh update     - обновить из репозитория GitHub
#   ./manage.sh uninstall  - удалить бота с сервера
# ==============================================================================

# Определение директории проекта (с надежным разрешением всех симлинков)
SOURCE="${BASH_SOURCE[0]}"
while [ -h "$SOURCE" ]; do
    DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
    SOURCE="$(readlink "$SOURCE")"
    [[ $SOURCE != /* ]] && SOURCE="$DIR/$SOURCE"
done
SCRIPT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
cd "$SCRIPT_DIR" || exit 1

# Цвета для вывода
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
CYAN='\033[0;36m'
BOLD='\033[1m'
NC='\033[0m' # No Color

COMPOSE_FILE="$SCRIPT_DIR/docker-compose.yml"

# Определение команды docker compose
if docker compose version >/dev/null 2>&1; then
    DOCKER_COMPOSE=(docker compose --project-directory "$SCRIPT_DIR" -f "$COMPOSE_FILE")
elif command -v docker-compose >/dev/null 2>&1; then
    DOCKER_COMPOSE=(docker-compose --project-directory "$SCRIPT_DIR" -f "$COMPOSE_FILE")
else
    echo -e "${RED}❌ Docker Compose не найден! Убедитесь, что Docker установлен.${NC}"
    exit 1
fi

get_container_status() {
    local status
    status=$("${DOCKER_COMPOSE[@]}" ps --status running -q 2>/dev/null)
    if [ -n "$status" ]; then
        echo "running"
    else
        echo "stopped"
    fi
}

show_header() {
    clear
    echo -e "${CYAN}${BOLD}"
    echo "=========================================================="
    echo "       🎅 ПАНЕЛЬ УПРАВЛЕНИЯ БОТОМ «ТАЙНЫЙ САНТА»          "
    echo "=========================================================="
    echo -e "${NC}"
}

cmd_status() {
    echo -e "${BOLD}--- Статус бота ---${NC}"
    local status
    status=$(get_container_status)
    if [ "$status" = "running" ]; then
        echo -e "Состояние: ${GREEN}🟢 РАБОТАЕТ (Running)${NC}\n"
        "${DOCKER_COMPOSE[@]}" ps
        echo ""
        echo -e "${CYAN}Использование ресурсов:${NC}"
        docker stats --no-stream --format "table {{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}\t{{.NetIO}}" 2>/dev/null | grep -E "secret_santa|NAME"
    else
        echo -e "Состояние: ${RED}🔴 ОСТАНОВЛЕН (Stopped)${NC}\n"
    fi

    if [ -f "data/database.db" ]; then
        echo ""
        echo -e "${YELLOW}База данных (SQLite):${NC}"
        python3 -c "
import sqlite3
try:
    conn = sqlite3.connect('data/database.db')
    cur = conn.cursor()
    users = cur.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    allowed = cur.execute('SELECT COUNT(*) FROM allowed_users').fetchone()[0]
    row_total = cur.execute(\"SELECT value FROM settings WHERE key='total_participants'\").fetchone()
    total = row_total[0] if row_total else '?'
    row_dist = cur.execute(\"SELECT value FROM meta WHERE key='auto_distribution_done'\").fetchone()
    dist = 'Да' if (row_dist and row_dist[0] == '1') else 'Нет'
    row_dl = cur.execute(\"SELECT value FROM settings WHERE key='registration_deadline'\").fetchone()
    deadline = row_dl[0] if row_dl else 'по умолчанию'
    conn.close()
    print(f'• Зарегистрировано участников: {users}/{total}')
    print(f'• В списке доступа (whitelist): {allowed}')
    print(f'• Распределение завершено: {dist}')
    print(f'• Дедлайн регистрации: {deadline}')
except Exception as e:
    print('• Ошибка чтения данных:', e)
" 2>/dev/null
    elif [ -f "data/database.json" ]; then
        echo ""
        echo -e "${YELLOW}База данных (JSON):${NC}"
        python3 -c "
import json
try:
    with open('data/database.json', 'r', encoding='utf-8') as f:
        d = json.load(f)
    users = len(d.get('users', {}))
    allowed = len(d.get('allowed_users', []))
    total = d.get('settings', {}).get('total_participants', '?')
    dist = 'Да' if d.get('auto_distribution_done') else 'Нет'
    deadline = d.get('settings', {}).get('registration_deadline', 'по умолчанию')
    print(f'• Зарегистрировано участников: {users}/{total}')
    print(f'• В списке доступа (whitelist): {allowed}')
    print(f'• Распределение завершено: {dist}')
    print(f'• Дедлайн регистрации: {deadline}')
except Exception as e:
    print('• Ошибка чтения данных:', e)
" 2>/dev/null
    fi
    echo ""
}

cmd_start() {
    echo -e "${YELLOW}🚀 Запуск контейнера бота...${NC}"
    "${DOCKER_COMPOSE[@]}" up -d
    if [ $? -eq 0 ]; then
        echo -e "${GREEN}✅ Бот успешно запущен!${NC}"
    else
        echo -e "${RED}❌ Ошибка запуска бота.${NC}"
    fi
}

cmd_stop() {
    echo -e "${YELLOW}⏹️ Остановка контейнера бота...${NC}"
    "${DOCKER_COMPOSE[@]}" down
    if [ $? -eq 0 ]; then
        echo -e "${GREEN}✅ Бот успешно остановлен!${NC}"
    else
        echo -e "${RED}❌ Ошибка остановки бота.${NC}"
    fi
}

cmd_restart() {
    echo -e "${YELLOW}🔄 Перезапуск бота...${NC}"
    "${DOCKER_COMPOSE[@]}" restart
    if [ $? -eq 0 ]; then
        echo -e "${GREEN}✅ Бот успешно перезапущен!${NC}"
    else
        echo -e "${RED}❌ Ошибка перезапуска. Пробуем пересоздать...${NC}"
        "${DOCKER_COMPOSE[@]}" down && "${DOCKER_COMPOSE[@]}" up -d
    fi
}

cmd_logs() {
    echo -e "${CYAN}📜 Просмотр логов в реальном времени (Ctrl+C для выхода):${NC}"
    echo "----------------------------------------------------------"
    "${DOCKER_COMPOSE[@]}" logs -f --tail=100
}

cmd_backup() {
    mkdir -p "$SCRIPT_DIR/backups"
    local ts
    ts=$(date +"%Y%m%d_%H%M%S")

    if [ -f "$SCRIPT_DIR/data/database.db" ]; then
        local backup_file="$SCRIPT_DIR/backups/manual_backup_${ts}.db"
        python3 -c "
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
" "$SCRIPT_DIR/data/database.db" "$backup_file"
        if [ $? -eq 0 ]; then
            echo -e "${GREEN}✅ Резервная копия SQLite успешно создана:${NC} ${backup_file}"
        else
            echo -e "${RED}❌ Ошибка при создании резервной копии SQLite.${NC}"
        fi
        return
    fi

    if [ -f "$SCRIPT_DIR/data/database.json" ]; then
        local backup_file="$SCRIPT_DIR/backups/manual_backup_${ts}.json"
        cp "$SCRIPT_DIR/data/database.json" "$backup_file"
        if [ $? -eq 0 ]; then
            echo -e "${GREEN}✅ Резервная копия успешно создана:${NC} ${backup_file}"
        else
            echo -e "${RED}❌ Ошибка при создании резервной копии.${NC}"
        fi
        return
    fi

    echo -e "${YELLOW}⚠️ Файл базы данных пока не создан ($SCRIPT_DIR/data/database.db).${NC}"
}

cmd_restore() {
    mkdir -p "$SCRIPT_DIR/backups"
    shopt -s nullglob
    local backups=("$SCRIPT_DIR/backups"/*.db "$SCRIPT_DIR/backups"/*.json)
    shopt -u nullglob
    if [ ${#backups[@]} -eq 0 ]; then
        echo -e "${RED}❌ В папке $SCRIPT_DIR/backups/ нет сохраненных резервных копий.${NC}"
        return
    fi

    echo -e "${CYAN}Доступные резервные копии:${NC}"
    local i=1
    for b in "${backups[@]}"; do
        echo -e "  ${BOLD}$i)${NC} $(basename "$b") ($(stat -c%y "$b" 2>/dev/null || date -r "$b"))"
        ((i++))
    done

    echo ""
    read -rp "Выберите номер копии для восстановления (или 0 для отмены): " choice
    if [[ ! "$choice" =~ ^[0-9]+$ ]] || [ "$choice" -le 0 ] || [ "$choice" -ge "$i" ]; then
        echo -e "${YELLOW}Отмена восстановления.${NC}"
        return
    fi

    local selected_backup="${backups[$((choice - 1))]}"
    echo -e "${YELLOW}⚠️ Выбрана копия: $selected_backup${NC}"
    read -rp "Вы уверены, что хотите восстановить эту копию? Текущие данные будут заменены (y/N): " confirm
    if [[ "$confirm" =~ ^[yYдД]$ ]]; then
        local ts
        ts=$(date +"%Y%m%d_%H%M%S")
        if [[ "$selected_backup" == *.db ]]; then
            "${DOCKER_COMPOSE[@]}" stop >/dev/null 2>&1 || true
            if [ -f "$SCRIPT_DIR/data/database.db" ]; then
                python3 -c "
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
" "$SCRIPT_DIR/data/database.db" "$SCRIPT_DIR/backups/pre_restore_backup_${ts}.db" 2>/dev/null || true
            fi
            rm -f "$SCRIPT_DIR/data/database.db-wal" "$SCRIPT_DIR/data/database.db-shm"
            cp "$selected_backup" "$SCRIPT_DIR/data/database.db"
            echo -e "${GREEN}✅ База данных SQLite восстановлена из $selected_backup!${NC}"
            echo -e "${YELLOW}Запускаем бота для применения изменений...${NC}"
            cmd_start
        else
            if [ -f "$SCRIPT_DIR/data/database.json" ]; then
                cp "$SCRIPT_DIR/data/database.json" "$SCRIPT_DIR/backups/pre_restore_backup_${ts}.json"
            fi
            cp "$selected_backup" "$SCRIPT_DIR/data/database.json"
            echo -e "${GREEN}✅ База данных восстановлена из $selected_backup!${NC}"
            echo -e "${YELLOW}Перезапускаем бота для применения изменений...${NC}"
            cmd_restart
        fi
    else
        echo -e "${YELLOW}Восстановление отменено.${NC}"
    fi
}

cmd_edit_env() {
    local editor="${EDITOR:-nano}"
    if ! command -v "$editor" >/dev/null 2>&1; then
        editor="vi"
    fi
    echo -e "${YELLOW}Открываем файл $SCRIPT_DIR/.env в редакторе $editor...${NC}"
    $editor "$SCRIPT_DIR/.env"
    read -rp "Перезапустить бота для применения новых настроек? (y/N): " restart_confirm
    if [[ "$restart_confirm" =~ ^[yYдД]$ ]]; then
        cmd_restart
    fi
}

cmd_update() {
    echo -e "${CYAN}🚀 Обновление бота из GitHub...${NC}"
    if [ ! -d "$SCRIPT_DIR/.git" ]; then
        echo -e "${RED}❌ Папка $SCRIPT_DIR не является git-репозиторием.${NC}"
        return
    fi

    echo -e "${YELLOW}1. Получение последних изменений (git pull)...${NC}"
    (cd "$SCRIPT_DIR" && git -c core.fileMode=false pull)
    if [ $? -ne 0 ]; then
        echo -e "${RED}❌ Ошибка при выполнении git pull.${NC}"
        return
    fi

    echo -e "${YELLOW}2. Пересборка Docker-образа и перезапуск...${NC}"
    "${DOCKER_COMPOSE[@]}" up -d --build
    if [ $? -eq 0 ]; then
        echo -e "${GREEN}✅ Бот успешно обновлен и перезапущен!${NC}"
    else
        echo -e "${RED}❌ Ошибка при сборке контейнера.${NC}"
    fi
}

cmd_uninstall() {
    echo -e "${RED}${BOLD}--- Удаление бота с сервера ---${NC}"
    echo -e "${YELLOW}Будут выполнены следующие действия:${NC}"
    echo -e "  • Остановка и удаление Docker-контейнера и образа бота"
    echo -e "  • Удаление глобальной команды ${BOLD}/usr/local/bin/santa${NC}"
    echo -e "  • При вашем подтверждении — удаление папки ${BOLD}$SCRIPT_DIR${NC} (включая .env, data/ и backups/)"
    echo ""
    read -rp "Продолжить удаление бота? (y/N): " confirm_uninstall
    if [[ ! "$confirm_uninstall" =~ ^[yYдД]$ ]]; then
        echo -e "${YELLOW}Удаление отменено.${NC}"
        return
    fi

    echo -e "${YELLOW}1. Останавливаем и удаляем контейнер и образ Docker...${NC}"
    "${DOCKER_COMPOSE[@]}" down --rmi local --remove-orphans

    echo -e "${YELLOW}2. Удаляем глобальную команду santa...${NC}"
    if [ -e "/usr/local/bin/santa" ]; then
        if [ "$EUID" -ne 0 ] && command -v sudo >/dev/null 2>&1; then
            sudo rm -f /usr/local/bin/santa
        else
            rm -f /usr/local/bin/santa
        fi
        echo -e "${GREEN}✓ Команда santa удалена.${NC}"
    else
        echo -e "${CYAN}• Команда /usr/local/bin/santa не найдена.${NC}"
    fi

    echo ""
    read -rp "Удалить также папку проекта $SCRIPT_DIR (включая базу данных и бэкапы)? (y/N): " confirm_files
    if [[ "$confirm_files" =~ ^[yYдД]$ ]]; then
        local target_dir="$SCRIPT_DIR"
        cd /tmp 2>/dev/null || cd /
        rm -rf "$target_dir"
        echo -e "${GREEN}✅ Папка $target_dir удалена. Бот полностью удалён с сервера!${NC}"
    else
        echo -e "${GREEN}✅ Контейнер, образ и команда santa удалены.${NC}"
        echo -e "${CYAN}• Файлы и база данных сохранены в: $SCRIPT_DIR${NC}"
    fi
    exit 0
}

interactive_menu() {
    while true; do
        show_header
        local status
        status=$(get_container_status)
        if [ "$status" = "running" ]; then
            echo -e "  Статус: ${GREEN}🟢 РАБОТАЕТ${NC}\n"
        else
            echo -e "  Статус: ${RED}🔴 ОСТАНОВЛЕН${NC}\n"
        fi

        echo -e "  ${BOLD}1)${NC} 📊 Подробный статус и статистика"
        echo -e "  ${BOLD}2)${NC} ▶️  Запустить бота"
        echo -e "  ${BOLD}3)${NC} ⏹️  Остановить бота"
        echo -e "  ${BOLD}4)${NC} 🔄 Перезапустить бота"
        echo -e "  ${BOLD}5)${NC} 📜 Просмотр логов (live logs)"
        echo -e "  ${BOLD}6)${NC} ⚙️  Редактировать настройки (.env)"
        echo -e "  ${BOLD}7)${NC} 💾 Создать резервную копию базы данных (бэкап)"
        echo -e "  ${BOLD}8)${NC} 📂 Восстановить базу данных из бэкапа"
        echo -e "  ${BOLD}9)${NC} 🚀 Обновить бота с GitHub (pull & rebuild)"
        echo -e "  ${BOLD}10)${NC} 🗑️  Удалить бота с сервера"
        echo -e "  ${BOLD}0)${NC} 🚪 Выход"
        echo ""
        read -rp "Выберите действие [0-10]: " choice

        case "$choice" in
            1)
                clear
                cmd_status
                read -rp "Нажмите Enter для возврата в меню..."
                ;;
            2)
                cmd_start
                sleep 2
                ;;
            3)
                cmd_stop
                sleep 2
                ;;
            4)
                cmd_restart
                sleep 2
                ;;
            5)
                cmd_logs
                ;;
            6)
                cmd_edit_env
                ;;
            7)
                cmd_backup
                sleep 2
                ;;
            8)
                cmd_restore
                read -rp "Нажмите Enter для продолжения..."
                ;;
            9)
                cmd_update
                read -rp "Нажмите Enter для продолжения..."
                ;;
            10)
                clear
                cmd_uninstall
                read -rp "Нажмите Enter для продолжения..."
                ;;
            0|q|Q)
                echo -e "${GREEN}До свидания! 🎅${NC}"
                exit 0
                ;;
            *)
                echo -e "${RED}Неверный ввод!${NC}"
                sleep 1
                ;;
        esac
    done
}

# Обработка аргументов командной строки
case "$1" in
    status)
        cmd_status
        ;;
    start)
        cmd_start
        ;;
    stop)
        cmd_stop
        ;;
    restart)
        cmd_restart
        ;;
    logs)
        cmd_logs
        ;;
    backup)
        cmd_backup
        ;;
    restore)
        cmd_restore
        ;;
    edit-env|env)
        cmd_edit_env
        ;;
    update)
        cmd_update
        ;;
    uninstall)
        cmd_uninstall
        ;;
    help|--help|-h)
        echo "Использование: $0 [status|start|stop|restart|logs|backup|restore|env|update|uninstall]"
        ;;
    "")
        interactive_menu
        ;;
    *)
        echo -e "${RED}Неизвестная команда: $1${NC}"
        echo "Использование: $0 [status|start|stop|restart|logs|backup|restore|env|update|uninstall]"
        exit 1
        ;;
esac
