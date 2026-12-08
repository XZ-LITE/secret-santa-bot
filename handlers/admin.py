import os
import re
import html
import datetime
import asyncio
import uuid
from aiogram import Router, F, Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.types import Message, CallbackQuery, FSInputFile
from aiogram.fsm.context import FSMContext
from aiogram.utils.keyboard import InlineKeyboardBuilder

from config import ADMIN_IDS, GIFT_BUDGET
from database import db
from states import (
    AdminAddUser,
    AdminSetParticipants,
    AdminSearchUser,
    AdminSetDeadline,
    AdminNotifyAll,
    AdminNotifyAllUsers,
    AdminEditDisplayName,
    AdminManualDistribution,
    AdminNotifySelected,
    AdminDirectMessage,
    AdminPairExclusions
)
from keyboards import (
    get_admin_keyboard,
    get_admin_distribution_keyboard,
    get_admin_exclusions_keyboard,
    get_admin_broadcasts_keyboard,
    get_admin_manage_users_keyboard,
    get_admin_settings_keyboard,
    get_admin_anonymity_keyboard,
    get_back_keyboard,
    get_users_keyboard,
    get_multi_select_keyboard,
    get_distribution_confirmation_keyboard,
    get_admin_users_list_keyboard,
    get_admin_user_card_keyboard,
    get_admin_user_del_confirm_keyboard,
    get_broadcast_preview_keyboard
)
from utils import (
    is_registration_open,
    format_admin_user_card,
    format_wish_links,
    format_recipient_info_for_santa,
    send_message_safe,
    build_registration_reminder
)
from custom_emojis import (
    E_USER, E_USERS, E_GIFT, E_GIFT_STAR, E_CHECK, E_CROSS,
    E_HOURGLASS, E_CALENDAR, E_CLOCK, E_MONEY, E_PARTY,
    E_EDIT, E_LINK, E_SPARKLES, E_STATS, E_WARNING,
    E_BELL, E_MESSAGE, E_INFO, E_FILE, E_ARCHIVE, E_TARGET,
    E_CROWN, E_DICE, E_PUZZLE, E_MEGAPHONE, E_BROADCAST, E_SETTINGS,
    E_ADD_USER, E_SEARCH, E_LOCK, E_BAN, emoji_id, render_text_with_custom_emojis
)
from services.notifications import notify_all_participants

admin_router = Router(name="admin")
game_delivery_lock = asyncio.Lock()
admin_router.callback_query.filter(F.from_user.id.in_(ADMIN_IDS))
admin_router.message.filter((F.text == "/admin") | F.from_user.id.in_(ADMIN_IDS))


async def _safe_edit_or_replace(callback: CallbackQuery, text: str, reply_markup=None) -> None:
    """Редактирует текстовое сообщение или заменяет фото-сообщение новым текстовым"""
    if callback.message.photo:
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode="HTML")
        return
    try:
        await callback.message.edit_text(text, reply_markup=reply_markup, parse_mode="HTML")
    except TelegramBadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        await callback.message.answer(text, reply_markup=reply_markup, parse_mode="HTML")

@admin_router.message(Command("admin"))
async def cmd_admin(message: Message, state: FSMContext):
    """Быстрый переход в админ-панель по команде /admin"""
    if message.from_user.id not in ADMIN_IDS:
        await message.answer(f"{E_CROSS} У вас нет прав администратора.", parse_mode="HTML")
        return
    await state.clear()
    deadline = await db.get_registration_deadline()
    is_open, time_left_msg = is_registration_open(deadline)
    
    await message.answer(
        f"{E_CROWN} <b>Панель администратора Тайного Санты</b>\n\n"
        f"{E_CALENDAR} <b>Дедлайн:</b> {deadline.strftime('%d.%m.%Y %H:%M')}\n"
        f"{time_left_msg}",
        reply_markup=get_admin_keyboard(),
        parse_mode="HTML"
    )

@admin_router.callback_query(F.data == "admin_panel")
async def admin_panel(callback: CallbackQuery, state: FSMContext):
    """Панель администратора"""
    await state.clear()
    if callback.from_user.id not in ADMIN_IDS:
        await callback.answer("У вас нет доступа к админ-панели", show_alert=True)
        return
    
    deadline = await db.get_registration_deadline()
    is_open, time_left_msg = is_registration_open(deadline)
    
    await callback.message.edit_text(
        f"{E_CROWN} <b>Панель администратора Тайного Санты</b>\n\n"
        f"{E_CALENDAR} <b>Дедлайн:</b> {deadline.strftime('%d.%m.%Y %H:%M')}\n"
        f"{time_left_msg}",
        reply_markup=get_admin_keyboard(),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data == "admin_stats")
async def admin_stats(callback: CallbackQuery):
    """Статистика участников"""
    count = await db.get_participants_count()
    total_participants = await db.get_total_participants()
    distribution_status = await db.get_distribution_status()
    unregistered = await db.get_unregistered_users()
    allowed_users = await db.get_allowed_users()
    
    deadline = await db.get_registration_deadline()
    is_open, time_left_msg = is_registration_open(deadline)
    
    not_added_count = max(0, total_participants - len(allowed_users))
    text = (
        f"{E_STATS} <b>Статистика участников:</b>\n"
        f"• Зарегистрировано анкет: <b>{count}/{total_participants}</b> участников\n"
        f"• В списке доступа (whitelist): <b>{len(allowed_users)}</b> чел.\n"
        f"• Ожидают регистрации из списка: <b>{len(unregistered)}</b> чел.\n"
    )
    if not_added_count > 0:
        text += f"• Ещё не добавлены в доступ: <b>{not_added_count}</b> чел.\n"
    
    text += (
        f"\n{E_GIFT} <b>Статус распределения:</b>\n<i>{distribution_status}</i>\n\n"
        f"{E_CALENDAR} <b>Дедлайн:</b> {deadline.strftime('%d.%m.%Y %H:%M')}\n"
        f"{E_MONEY} <b>Бюджет подарка:</b> {GIFT_BUDGET} рублей\n\n"
        f"{time_left_msg}"
    )
    
    if not_added_count > 0:
        text += (
            f"\n\n{E_WARNING} <b>ВНИМАНИЕ:</b>\n"
            f"В списке доступа только {len(allowed_users)} пользователей, а нужно {total_participants}.\n"
            f"Добавьте остальных {not_added_count} чел. через раздел участников или попросите их подать заявку в боте."
        )
    elif unregistered:
        text += f"\n\n{E_FILE} <b>Ожидающие регистрации пользователи (ID):</b>\n"
        for uid in unregistered[:10]:
            text += f"• <code>{uid}</code>\n"
        if len(unregistered) > 10:
            text += f"• ... и еще {len(unregistered) - 10}"
    
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", callback_data="admin_panel", icon_custom_emoji_id=emoji_id("back"))
    keyboard.button(text="Отправить напоминания", callback_data="admin_remind", icon_custom_emoji_id=emoji_id("remind"))
    keyboard.adjust(1)
    
    await callback.message.edit_text(text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_manage_users")
async def admin_manage_users(callback: CallbackQuery, state: FSMContext):
    """Управление участниками"""
    await state.clear()
    requests = await db.get_all_access_requests()
    pending_count = len(requests)
    text = f"{E_USERS} <b>Управление участниками</b>\n\nВыберите действие:"
    if pending_count > 0:
        text += f"\n\n{E_BELL} Ожидают одобрения заявок: <b>{pending_count}</b>"
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_manage_users_keyboard(pending_count),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data == "admin_pending_requests")
@admin_router.callback_query(F.data.regexp(r"^admin_pending_requests_[0-9]+$"))
async def admin_pending_requests(callback: CallbackQuery):
    """Просмотр ожидающих заявок на доступ"""
    requests = await db.get_all_access_requests()
    if not requests:
        await callback.message.edit_text(
            f"{E_INFO} Нет ожидающих заявок на доступ.",
            reply_markup=get_back_keyboard("admin_manage_users"),
            parse_mode="HTML"
        )
        await callback.answer()
        return
    
    keyboard = InlineKeyboardBuilder()
    text = f"{E_BELL} <b>Ожидающие заявки на доступ ({len(requests)}):</b>\n\n"
    page_size = 8
    last_page = (len(requests) - 1) // page_size
    page_arg = callback.data.removeprefix("admin_pending_requests_")
    page = min(int(page_arg), last_page) if page_arg.isdigit() else 0
    start = page * page_size
    for uid_str, req_data in list(requests.items())[start:start + page_size]:
        name = (req_data.get("full_name") or f"ID {uid_str}")[:120]
        if req_data.get("username"):
            name += f" (@{req_data['username']})"
        text += f"• {html.escape(name, quote=False)} (<code>ID: {uid_str}</code>)\n"
        request_id = req_data.get("request_id", "legacy")
        keyboard.button(text=f"Одобрить {name[:12]}", callback_data=f"approve_user_{uid_str}_{request_id}", icon_custom_emoji_id=emoji_id("check"))
        keyboard.button(text=f"Отклонить {name[:12]}", callback_data=f"reject_user_{uid_str}_{request_id}", icon_custom_emoji_id=emoji_id("cross"))

    keyboard.adjust(2)
    if last_page:
        navigation = InlineKeyboardBuilder()
        if page > 0:
            navigation.button(text="Предыдущая", callback_data=f"admin_pending_requests_{page - 1}")
        if page < last_page:
            navigation.button(text="Следующая", callback_data=f"admin_pending_requests_{page + 1}")
        keyboard.row(*navigation.buttons)
        text += f"\nСтраница {page + 1} из {last_page + 1}"
    keyboard.button(text="Назад", callback_data="admin_manage_users", icon_custom_emoji_id=emoji_id("back"))
    await callback.message.edit_text(text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data.startswith(("approve_user_", "reject_user_")))
async def admin_resolve_access_request(callback: CallbackQuery, bot: Bot):
    approve = callback.data.startswith("approve_user_")
    prefix = "approve_user_" if approve else "reject_user_"
    uid, _, request_id = callback.data.removeprefix(prefix).partition("_")
    request = await db.resolve_access_request(int(uid), request_id, approve) if uid.isdecimal() and request_id else None
    if request is None:
        await callback.answer("Заявка уже обработана или кнопка устарела. Откройте список заявок.", show_alert=True)
        return

    user_id = int(uid)
    name = request.get("full_name") or f"ID {user_id}"
    if request.get("username"):
        name += f" (@{request['username']})"
    name = html.escape(name, quote=False)
    if approve:
        result = f"{E_CHECK} <b>Заявка одобрена!</b>"
        notification = f"{E_PARTY} Ваша заявка одобрена. Нажмите /start, чтобы зарегистрироваться!"
    else:
        result = f"{E_CROSS} <b>Заявка отклонена.</b>"
        notification = f"{E_CROSS} Ваша заявка на участие в Тайном Санте отклонена."

    await callback.answer()
    await send_message_safe(bot, user_id, notification, parse_mode="HTML")
    await _safe_edit_or_replace(
        callback, f"{result}\n\n{E_USER} Пользователь: {name}\n• ID: <code>{user_id}</code>",
        get_back_keyboard("admin_pending_requests"),
    )

@admin_router.callback_query(F.data == "admin_add_user")
async def admin_add_user_menu(callback: CallbackQuery, state: FSMContext):
    """Добавление участника"""
    allowed_users = await db.get_allowed_users()
    total_participants = await db.get_total_participants()
    
    await callback.message.edit_text(
        f"{E_ADD_USER} <b>Добавление участника</b>\n\n"
        f"{E_STATS} <b>Текущая ситуация:</b>\n"
        f"• Нужно участников: <b>{total_participants}</b>\n"
        f"• В списке доступа: <b>{len(allowed_users)}</b>\n"
        f"• Не хватает: <b>{max(0, total_participants - len(allowed_users))}</b>\n\n"
        f"Отправьте Telegram ID пользователя для добавления:\n"
        "(ID можно получить у пользователя или использовать @username)\n\n"
        "Просто отправьте ID или нажмите «Назад»:",
        reply_markup=get_back_keyboard("admin_manage_users"),
        parse_mode="HTML"
    )
    await state.set_state(AdminAddUser.entering_user_id)
    await callback.answer()

@admin_router.message(AdminAddUser.entering_user_id)
async def admin_add_user_process(message: Message, state: FSMContext):
    """Обработка добавления пользователя"""
    user_input = (message.text or "").strip()
    
    if user_input.startswith('@'):
        username = user_input[1:].lower()
        # Проверяем заявки на доступ
        requests = await db.get_all_access_requests()
        matched_uid = None
        for uid_str, request in requests.items():
            if (request.get("username") or "").lower() == username:
                candidate = int(uid_str)
                if await db.resolve_access_request(candidate, request.get("request_id", "legacy"), approve=True):
                    matched_uid = candidate
                break

        if matched_uid:
            await state.clear()
            keyboard = InlineKeyboardBuilder()
            keyboard.button(text="Открыть карточку", callback_data=f"admin_user_view_{matched_uid}", icon_custom_emoji_id=emoji_id("user"))
            keyboard.button(text="Список участников", callback_data="admin_users_list", icon_custom_emoji_id=emoji_id("users"))
            keyboard.adjust(1)
            await message.answer(
                f"{E_PARTY} Найдена заявка от <b>@{username}</b> (<code>ID: {matched_uid}</code>)!\n\n"
                f"Заявка автоматически одобрена, пользователь добавлен в игру.",
                reply_markup=keyboard.as_markup(),
                parse_mode="HTML"
            )
            return

        await message.answer(
            f"{E_INFO} Бот пока не встречал пользователя <b>@{html.escape(username)}</b>.\n\n"
            f"Чтобы добавить его, есть два простых варианта:\n"
            f"1. Попросите его перейти в бота и нажать <i>«Подать заявку на участие»</i> — вам сразу придет кнопка подтверждения.\n"
            f"2. Или отправьте его числовой Telegram ID (его можно узнать через @userinfobot).",
            parse_mode="HTML"
        )
        return
    elif user_input.isascii() and user_input.isdigit():
        user_id = int(user_input)
    else:
        await message.answer(f"{E_CROSS} Пожалуйста, введите числовой Telegram ID", parse_mode="HTML")
        return
    
    allowed_users = await db.get_allowed_users()
    if user_id in allowed_users:
        await message.answer(f"{E_CROSS} Пользователь с ID <code>{user_id}</code> уже добавлен", parse_mode="HTML")
    else:
        success = await db.add_allowed_user(user_id)
        if success:
            total_participants = await db.get_total_participants()
            await message.answer(
                f"{E_CHECK} Пользователь с ID <code>{user_id}</code> успешно добавлен!\n\n"
                f"{E_STATS} Теперь в списке доступа: <b>{len(allowed_users) + 1}</b> пользователей\n"
                f"{E_TARGET} Целевое количество: <b>{total_participants}</b>",
                parse_mode="HTML"
            )
        else:
            await message.answer(f"{E_CROSS} Ошибка при добавлении пользователя", parse_mode="HTML")
    
    await state.clear()
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", callback_data="admin_manage_users", icon_custom_emoji_id=emoji_id("back"))
    await message.answer("Выберите действие:", reply_markup=keyboard.as_markup(), parse_mode="HTML")

async def _build_admin_users_list():
    users = await db.get_all_users()
    allowed_users = await db.get_allowed_users()
    
    users_list = []
    seen_ids = set()
    
    # 1. Зарегистрированные участники
    for uid_str, udata in users.items():
        uid = int(uid_str)
        users_list.append({
            "id": uid,
            "registered": True,
            "display_name": udata.get("display_name", ""),
            "username": udata.get("username", ""),
            "key": udata.get("key"),
            "user_data": udata
        })
        seen_ids.add(uid)
        
    # 2. Ожидающие регистрации из белого списка
    for uid in allowed_users:
        if uid not in seen_ids:
            users_list.append({
                "id": uid,
                "registered": False,
                "display_name": "",
                "username": "",
                "key": None,
                "user_data": None
            })
    return users_list

@admin_router.callback_query(F.data == "admin_users_list")
async def admin_users_list(callback: CallbackQuery, state: FSMContext):
    """Интерактивный список участников с карточками"""
    await state.clear()
    users_list = await _build_admin_users_list()
    if not users_list:
        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="Добавить участника", callback_data="admin_add_user", icon_custom_emoji_id=emoji_id("add_user"))
        keyboard.button(text="Назад", callback_data="admin_manage_users", icon_custom_emoji_id=emoji_id("back"))
        keyboard.adjust(1)
        await callback.message.edit_text(f"{E_INFO} Список участников пуст.", reply_markup=keyboard.as_markup(), parse_mode="HTML")
        await callback.answer()
        return
    
    count = await db.get_participants_count()
    total = await db.get_total_participants()
    text = (
        f"{E_USERS} <b>Управление участниками</b>\n\n"
        f"• Зарегистрировано анкет: <b>{count}/{total}</b> чел.\n"
        f"• Всего в списке доступа: <b>{len(users_list)}</b> чел.\n\n"
        f"Нажмите на любого участника, чтобы открыть его карточку и управлять им:"
    )
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_users_list_keyboard(users_list, page=0),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data.startswith("admin_users_page_"))
async def admin_users_page(callback: CallbackQuery):
    """Переключение страницы списка участников"""
    page = int(callback.data.replace("admin_users_page_", ""))
    users_list = await _build_admin_users_list()
    count = await db.get_participants_count()
    total = await db.get_total_participants()
    text = (
        f"{E_USERS} <b>Управление участниками</b>\n\n"
        f"• Зарегистрировано анкет: <b>{count}/{total}</b> чел.\n"
        f"• Всего в списке доступа: <b>{len(users_list)}</b> чел.\n\n"
        f"Нажмите на любого участника, чтобы открыть его карточку:"
    )
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_users_list_keyboard(users_list, page=page),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data.startswith("admin_user_view_"))
async def admin_user_view(callback: CallbackQuery, state: FSMContext):
    """Просмотр карточки участника"""
    await state.clear()
    uid = int(callback.data.replace("admin_user_view_", ""))
    user_data = await db.get_user(uid)
    is_registered = user_data is not None and user_data.get("registered", False)
    all_users = await db.get_all_users()
    
    text = format_admin_user_card(
        user_id=uid,
        user_data=user_data,
        is_registered=is_registered,
        all_users=all_users
    )
    await _safe_edit_or_replace(
        callback,
        text,
        reply_markup=get_admin_user_card_keyboard(uid, is_registered=is_registered),
    )
    await callback.answer()

@admin_router.callback_query(F.data.startswith("admin_user_edit_name_"))
async def admin_user_edit_name(callback: CallbackQuery, state: FSMContext):
    """Запрос нового имени для участника"""
    uid = int(callback.data.replace("admin_user_edit_name_", ""))
    user_data = await db.get_user(uid)
    current_name = (user_data.get("display_name") or user_data.get("username") or f"ID {uid}") if user_data else f"ID {uid}"
    current_name = html.escape(current_name, quote=False)
    
    await state.update_data(user_id=uid)
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Отмена", callback_data=f"admin_user_view_{uid}", icon_custom_emoji_id=emoji_id("cross"))
    
    await callback.message.edit_text(
        f"{E_EDIT} <b>Изменение имени участника</b>\n\n"
        f"Текущее имя: <b>{current_name}</b> (<code>ID: {uid}</code>)\n\n"
        f"Введите новое реальное имя и фамилию (например, <i>Иван Иванов</i>):",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML"
    )
    await state.set_state(AdminEditDisplayName.entering_display_name)
    await callback.answer()

@admin_router.message(AdminEditDisplayName.entering_display_name)
async def admin_edit_display_name_process(message: Message, state: FSMContext):
    """Сохранение нового имени участника"""
    display_name = (message.text or "").strip()
    state_data = await state.get_data()
    user_id = state_data.get("user_id")
    
    if not user_id:
        await message.answer(f"{E_CROSS} Ошибка: не найден ID пользователя", parse_mode="HTML")
        await state.clear()
        return
    
    if not display_name:
        await message.answer(f"{E_CROSS} Имя не может быть пустым. Введите имя и фамилию текстом:", parse_mode="HTML")
        return
    
    if len(display_name) > 50:
        await message.answer(f"{E_CROSS} Слишком длинное имя. Максимум 50 символов.", parse_mode="HTML")
        return
    
    success = await db.update_display_name(user_id, display_name)
    await state.clear()
    
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Вернуться к карточке", callback_data=f"admin_user_view_{user_id}", icon_custom_emoji_id=emoji_id("user"))
    keyboard.button(text="Список участников", callback_data="admin_users_list", icon_custom_emoji_id=emoji_id("users"))
    keyboard.adjust(1)
    
    if success:
        await message.answer(
            f"{E_CHECK} Имя участника успешно обновлено на: <b>{html.escape(display_name, quote=False)}</b>!",
            reply_markup=keyboard.as_markup(),
            parse_mode="HTML"
        )
    else:
        await message.answer(f"{E_CROSS} Ошибка при обновлении имени пользователя.", reply_markup=keyboard.as_markup(), parse_mode="HTML")

@admin_router.callback_query(F.data.startswith("admin_user_reset_"))
async def admin_user_reset(callback: CallbackQuery):
    """Сброс лимитов изменений участника в 1 клик"""
    uid = int(callback.data.replace("admin_user_reset_", ""))
    success = await db.reset_user_changes(uid, "all")
    if success:
        await callback.answer("Лимиты изменений успешно сброшены!", show_alert=True)
    else:
        await callback.answer("Не удалось сбросить лимиты (возможно, распределение уже завершено)", show_alert=True)
    
    user_data = await db.get_user(uid)
    all_users = await db.get_all_users()
    text = format_admin_user_card(
        user_id=uid,
        user_data=user_data,
        is_registered=True,
        all_users=all_users
    )
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_user_card_keyboard(uid, is_registered=True),
        parse_mode="HTML"
    )

@admin_router.callback_query(F.data.startswith("admin_user_remind_"))
async def admin_user_remind_one(callback: CallbackQuery, bot: Bot):
    """Персональное напоминание незарегистрированному пользователю"""
    uid = int(callback.data.replace("admin_user_remind_", ""))
    deadline = await db.get_registration_deadline()
    msg = (
        f"{E_BELL} <b>Персональное напоминание от Тайного Санты!</b>\n\n"
        f"Вы включены в список участников игры. Пожалуйста, не забудьте зарегистрироваться до <b>{deadline.strftime('%d.%m.%Y %H:%M')}</b>!\n\n"
        f"Нажмите /start, чтобы заполнить короткую анкету и загадать подарок."
    )
    success, _ = await send_message_safe(bot, uid, msg, parse_mode="HTML")
    if success:
        await db.update_last_reminder(uid)
        await callback.answer("Персональное напоминание отправлено!", show_alert=True)
    else:
        await callback.answer("Не удалось отправить (пользователь ещё ни разу не запускал бота)", show_alert=True)

@admin_router.callback_query(F.data.startswith("admin_user_msg_"))
async def admin_user_msg_start(callback: CallbackQuery, state: FSMContext):
    """Отправка личного сообщения участнику"""
    uid = int(callback.data.replace("admin_user_msg_", ""))
    user_data = await db.get_user(uid)
    name = (user_data.get("display_name") or user_data.get("username") or f"ID {uid}") if user_data else f"ID {uid}"
    name = html.escape(name, quote=False)
    
    await state.clear()
    await state.update_data(target_user_id=uid, target_user_name=name)
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Отмена", callback_data=f"admin_user_view_{uid}", icon_custom_emoji_id=emoji_id("cross"))
    
    await callback.message.edit_text(
        f"{E_MESSAGE} <b>Личное сообщение участнику</b>\n\n"
        f"Получатель: <b>{name}</b> (<code>ID: {uid}</code>)\n\n"
        f"Отправьте текст сообщения или <b>фотографию с подписью</b>:\n\n"
        f"<blockquote>• Премиум эмодзи: выберите в клавиатуре или укажите шорткод (например, <code>:gift:</code>, <code>:party:</code>, <code>:star:</code>, <code>:bell:</code>)\n"
        f"• Форматирование: жирный, курсив, цитаты, спойлеры\n"
        f"• Перед отправкой будет доступен предпросмотр</blockquote>",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML"
    )
    await state.set_state(AdminDirectMessage.entering_message)
    await callback.answer()

@admin_router.message(AdminDirectMessage.entering_message)
async def admin_user_msg_send(message: Message, state: FSMContext):
    """Предпросмотр личного сообщения участнику"""
    state_data = await state.get_data()
    uid = state_data.get("target_user_id")
    name = state_data.get("target_user_name", f"ID {uid}")
    
    if not uid:
        await message.answer(f"{E_CROSS} Ошибка: не найден получатель.", parse_mode="HTML")
        await state.clear()
        return
    
    if await prepare_and_show_broadcast_preview(
        message=message,
        state=state,
        recipient_ids=[int(uid)],
        target_desc=f"{name} (ID: {uid})",
        header=f"{E_MESSAGE} <b>Личное сообщение от организатора Тайного Санты:</b>",
        cancel_callback=f"admin_user_view_{uid}",
        back_state=AdminDirectMessage.entering_message
    ):
        await state.set_state(AdminDirectMessage.confirming)

@admin_router.callback_query(F.data.startswith("admin_user_del_confirm_"))
async def admin_user_del_confirm(callback: CallbackQuery):
    """Подтверждение удаления участника"""
    uid = int(callback.data.replace("admin_user_del_confirm_", ""))
    if uid in ADMIN_IDS:
        await callback.answer("Нельзя удалить администратора!", show_alert=True)
        return
    
    user_data = await db.get_user(uid)
    name = (user_data.get("display_name") or user_data.get("username") or f"ID {uid}") if user_data else f"ID {uid}"
    name = html.escape(name, quote=False)
    
    text = (
        f"{E_WARNING} <b>Подтверждение удаления</b>\n\n"
        f"Вы действительно хотите удалить участника <b>{name}</b> (<code>ID: {uid}</code>) из Тайного Санты?\n\n"
        f"Его анкета, желания и доступ к игре будут полностью аннулированы."
    )
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_user_del_confirm_keyboard(uid),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data.startswith("admin_user_del_do_"))
async def admin_user_del_do(callback: CallbackQuery):
    """Выполнение удаления участника"""
    uid = int(callback.data.replace("admin_user_del_do_", ""))
    if uid in ADMIN_IDS:
        await callback.answer("Нельзя удалить администратора!", show_alert=True)
        return
    
    success = await db.remove_allowed_user(uid)
    if success:
        await callback.answer("Участник успешно удалён!", show_alert=True)
    else:
        await callback.answer("Нельзя удалить участника после распределения (сначала сбросьте распределение)", show_alert=True)
    
    users_list = await _build_admin_users_list()
    count = await db.get_participants_count()
    total = await db.get_total_participants()
    text = (
        f"{E_USERS} <b>Управление участниками</b>\n\n"
        f"• Зарегистрировано анкет: <b>{count}/{total}</b> чел.\n"
        f"• Всего в списке доступа: <b>{len(users_list)}</b> чел.\n\n"
        f"Нажмите на любого участника, чтобы открыть его карточку:"
    )
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_users_list_keyboard(users_list, page=0),
        parse_mode="HTML"
    )

@admin_router.callback_query(F.data.in_({"admin_remove_user", "admin_edit_display_name", "admin_reset_changes"}))
async def admin_redirect_to_users_list(callback: CallbackQuery, state: FSMContext):
    """Перенаправление устаревших меню в интерактивный список участников"""
    await admin_users_list(callback, state)

@admin_router.callback_query(F.data == "admin_noop")
async def admin_noop(callback: CallbackQuery):
    """Пустой обработчик для информационных кнопок пагинации"""
    await callback.answer()

@admin_router.callback_query(F.data == "admin_set_participants")
async def admin_set_participants_menu(callback: CallbackQuery, state: FSMContext):
    """Установка количества участников"""
    current_count = await db.get_total_participants()
    allowed_users = await db.get_allowed_users()
    
    await callback.message.edit_text(
        f"{E_TARGET} <b>Установка количества участников</b>\n\n"
        f"Текущее количество: <b>{current_count}</b>\n"
        f"Пользователей в списке доступа: <b>{len(allowed_users)}</b>\n\n"
        f"Введите новое количество участников (от 2 до 500):",
        reply_markup=get_back_keyboard("admin_manage_users"),
        parse_mode="HTML"
    )
    await state.set_state(AdminSetParticipants.entering_count)
    await callback.answer()

@admin_router.message(AdminSetParticipants.entering_count)
async def admin_set_participants_process(message: Message, state: FSMContext):
    """Обработка установки количества участников"""
    user_input = (message.text or "").strip()
    if not (user_input.isascii() and user_input.isdigit()):
        await message.answer(f"{E_CROSS} Пожалуйста, введите число", parse_mode="HTML")
        return
    
    new_count = int(user_input)
    if new_count < 2 or new_count > 500:
        await message.answer(f"{E_CROSS} Количество участников должно быть от 2 до 500", parse_mode="HTML")
        return
    
    registered_count = await db.get_participants_count()
    if new_count < registered_count:
        await message.answer(
            f"{E_CROSS} Нельзя установить количество меньше уже зарегистрированных участников!\n"
            f"Сейчас зарегистрировано: <b>{registered_count}</b> участников.",
            parse_mode="HTML"
        )
        return
    
    await db.set_total_participants(new_count)
    allowed_users = await db.get_allowed_users()
    registered_count = await db.get_participants_count()
    
    await message.answer(
        f"{E_CHECK} <b>Количество участников изменено!</b>\n\n"
        f"{E_TARGET} Новое количество: <b>{new_count}</b>\n\n"
        f"{E_STATS} <b>Статистика:</b>\n"
        f"• Зарегистрировано: <b>{registered_count}/{new_count}</b>\n"
        f"• В списке доступа: <b>{len(allowed_users)}</b> пользователей\n"
        f"• Не хватает пользователей: <b>{max(0, new_count - len(allowed_users))}</b>",
        parse_mode="HTML"
    )
    
    await state.clear()
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_manage_users")
    await message.answer("Выберите действие:", reply_markup=keyboard.as_markup())

@admin_router.callback_query(F.data == "admin_search_user")
async def admin_search_user_menu(callback: CallbackQuery, state: FSMContext):
    """Поиск участника"""
    await callback.message.edit_text(
        f"{E_SEARCH} <b>Поиск участника</b>\n\n"
        "Отправьте любое из значений:\n"
        "• Имя или фамилию (например: <i>Иван</i> или <i>Смирнова</i>)\n"
        "• Telegram @username (например: <i>@ivanov</i>)\n"
        "• Секретный ключ (например: <i>10001</i> или <i>#10001</i>)\n"
        "• Telegram ID (например: <i>123456789</i>)\n"
        "• Часть желаемого подарка (например: <i>наушники</i>)\n\n"
        "Введите поисковый запрос:",
        reply_markup=get_back_keyboard("admin_manage_users"),
        parse_mode="HTML"
    )
    await state.set_state(AdminSearchUser.entering_query)
    await callback.answer()

@admin_router.message(AdminSearchUser.entering_query)
async def admin_search_user_process(message: Message, state: FSMContext):
    """Обработка поиска участника"""
    query = (message.text or "").strip()
    if not query:
        await message.answer(f"{E_CROSS} Пожалуйста, введите запрос для поиска", parse_mode="HTML")
        return
    
    results = await db.search_users(query)
    if not results:
        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="Попробовать снова", icon_custom_emoji_id=emoji_id("search"), callback_data="admin_search_user")
        keyboard.button(text="Список участников", icon_custom_emoji_id=emoji_id("users"), callback_data="admin_users_list")
        keyboard.adjust(1)
        await message.answer(f"{E_CROSS} По запросу «<b>{html.escape(query, quote=False)}</b>» участники не найдены.", reply_markup=keyboard.as_markup(), parse_mode="HTML")
        await state.clear()
        return
    
    keyboard = InlineKeyboardBuilder()
    for uid_str, udata in results[:10]:
        uid = int(uid_str)
        if udata.get("registered", True):
            name = udata.get("display_name") or udata.get("username") or f"ID {uid}"
            key_str = f" #{udata.get('key')}" if udata.get("key") else ""
            raw_u = (udata.get("username") or "").strip().lstrip('@')
            uname_str = f" (@{raw_u})" if raw_u and re.match(r'^[a-zA-Z0-9_]{3,32}$', raw_u) and raw_u != name else ""
            btn_text = f"{name}{uname_str}{key_str}"
            btn_icon = emoji_id("user")
        else:
            btn_text = f"ID {uid} (не заполнил анкету)"
            btn_icon = emoji_id("hourglass")
        
        if len(btn_text) > 40:
            btn_text = btn_text[:37] + "..."
        keyboard.button(text=btn_text, icon_custom_emoji_id=btn_icon, callback_data=f"admin_user_view_{uid}")
    
    keyboard.button(text="Новый поиск", icon_custom_emoji_id=emoji_id("search"), callback_data="admin_search_user")
    keyboard.button(text="Список участников", icon_custom_emoji_id=emoji_id("users"), callback_data="admin_users_list")
    keyboard.adjust(*( [1] * min(len(results), 10) + [1, 1] ))
    
    await message.answer(
        f"{E_SEARCH} Найдено участников по запросу «<b>{html.escape(query, quote=False)}</b>»: <b>{len(results)}</b>\n\n"
        f"Нажмите на участника, чтобы открыть его карточку и управлять им:",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML"
    )
    await state.clear()

@admin_router.callback_query(F.data == "admin_export_excel")
async def admin_export_excel(callback: CallbackQuery, bot: Bot):
    """Экспорт данных в Excel"""
    await callback.message.edit_text(f"{E_ARCHIVE} Экспорт данных в Excel...", parse_mode="HTML")
    try:
        excel_path = await db.export_to_excel()
        excel_file = FSInputFile(excel_path)
        await bot.send_document(
            chat_id=callback.from_user.id,
            document=excel_file,
            caption=f"{E_STATS} <b>Экспорт данных Тайного Санты в Excel</b>\n"
                   f"{E_CALENDAR} Дата: <b>{datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}</b>\n"
                   f"{E_USERS} Участников: <b>{await db.get_participants_count()}/{await db.get_total_participants()}</b>\n"
                   f"{E_MONEY} Бюджет: <b>{GIFT_BUDGET} рублей</b>",
            parse_mode="HTML"
        )
        try:
            os.remove(excel_path)
        except OSError:
            pass
        await callback.message.edit_text(
            f"{E_CHECK} Данные успешно экспортированы в Excel!",
            reply_markup=get_back_keyboard("admin_panel"),
            parse_mode="HTML"
        )
    except Exception as e:
        await callback.message.edit_text(
            f"{E_CROSS} Ошибка при экспорте в Excel: {html.escape(str(e), quote=False)}",
            reply_markup=get_back_keyboard("admin_panel"),
            parse_mode="HTML"
        )
    
    await callback.answer()

@admin_router.callback_query(F.data == "admin_backup")
async def admin_backup(callback: CallbackQuery, bot: Bot):
    """Резервное копирование базы данных"""
    await callback.message.edit_text(f"{E_FILE} Создание резервной копии...", parse_mode="HTML")
    try:
        backup_path = await db.create_backup()
        backup_file = FSInputFile(backup_path)
        await bot.send_document(
            chat_id=callback.from_user.id,
            document=backup_file,
            caption=f"{E_FILE} <b>Резервная копия базы данных</b>\n"
                   f"{E_CALENDAR} Дата: <b>{datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}</b>\n"
                   f"{E_USERS} Участников: <b>{await db.get_participants_count()}/{await db.get_total_participants()}</b>",
            parse_mode="HTML"
        )
        await callback.message.edit_text(
            f"{E_CHECK} Резервная копия успешно создана и отправлена!",
            reply_markup=get_back_keyboard("admin_panel"),
            parse_mode="HTML"
        )
    except Exception as e:
        await callback.message.edit_text(
            f"{E_CROSS} Ошибка при создании резервной копии: {html.escape(str(e), quote=False)}",
            reply_markup=get_back_keyboard("admin_panel"),
            parse_mode="HTML"
        )
    
    await callback.answer()

@admin_router.callback_query(F.data == "admin_settings")
async def admin_settings(callback: CallbackQuery, state: FSMContext):
    """Настройки"""
    await state.clear()
    current_count = await db.get_total_participants()
    deadline = await db.get_registration_deadline()
    allowed_users = await db.get_allowed_users()
    anon_mode = await db.get_anonymity_mode()
    mode_name = {"code": "Код (#10001)", "name": "По имени", "gender": "По полу"}.get(anon_mode, anon_mode)
    is_mod = await db.is_moderation_enabled()
    is_filter = await db.is_filter_enabled()
    is_chat = await db.is_chat_enabled()
    
    text = (
        f"{E_SETTINGS} <b>Настройки бота</b>\n\n"
        f"{E_TARGET} Количество участников: <b>{current_count}</b>\n"
        f"{E_USERS} Пользователей в списке доступа: <b>{len(allowed_users)}</b>\n"
        f"{E_CLOCK} Регистрация открыта до: <b>{deadline.strftime('%d.%m.%Y %H:%M')}</b>\n"
        f"{E_MONEY} Бюджет подарка: <b>{GIFT_BUDGET} рублей</b>\n\n"
        f"{E_LOCK} <b>Приватность и переписка:</b>\n"
        f"• Режим подопечного: <b>{mode_name}</b>\n"
        f"• Фильтр стоп-слов: <b>{'ВКЛ' if is_filter else 'ВЫКЛ'}</b>\n"
        f"• Премодерация записок: <b>{'ВКЛ' if is_mod else 'ВЫКЛ'}</b>\n"
        f"• Анонимный чат: <b>{'ВКЛ' if is_chat else 'ВЫКЛ'}</b>"
    )
    await callback.message.edit_text(text, reply_markup=get_admin_settings_keyboard(moderation_enabled=is_mod), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_anonymity_menu")
async def admin_anonymity_menu(callback: CallbackQuery, state: FSMContext):
    """Меню управления анонимностью, фильтрами и чатом"""
    await state.clear()
    await _render_anonymity_menu(callback)
    await callback.answer()

async def _render_anonymity_menu(callback: CallbackQuery):
    """Отрисовывает меню приватности (без ответа на callback)"""
    mode = await db.get_anonymity_mode()
    is_filter = await db.is_filter_enabled()
    is_mod = await db.is_moderation_enabled()
    is_chat = await db.is_chat_enabled()
    stats = await db.get_notes_stats()
    
    if mode == "name":
        mode_title = "По имени (Классика)"
        mode_expl = "Санта видит имя подопечного в сообщении и карточке."
    elif mode == "gender":
        mode_title = "По полу (Парню / Девушке)"
        mode_expl = "Санта видит только пол подопечного («парню» или «девушке») и его код подарка."
    else:
        mode_title = "Строгий код подарка"
        mode_expl = "Имя и пол полностью скрыты. Санта видит только уникальный код подопечного (например, #48291)."
        
    filter_status = "Включен" if is_filter else "Выключен"
    filter_icon = E_CHECK if is_filter else E_CROSS
    
    mod_status = "Включена" if is_mod else "Выключена"
    mod_icon = E_CHECK if is_mod else E_CROSS
    
    chat_status = "Включен" if is_chat else "Выключен"
    chat_icon = E_CHECK if is_chat else E_CROSS
    
    text = (
        f"{E_LOCK} <b>Центр приватности и анонимного чата</b>\n"
        f"<blockquote><i>Управление видимостью участников, фильтрацией сообщений и анонимным общением</i></blockquote>\n\n"
        f"<b>1. Режим раскрытия подопечного:</b>\n"
        f"• Текущий: <b>{mode_title}</b>\n"
        f"• <i>{mode_expl}</i>\n\n"
        f"<b>2. Автофильтр деанонимизации:</b> {filter_icon} <b>{filter_status}</b>\n"
        f"• <i>Блокирует попытки раскрыть личность через вопросы (проверки на имя, пол, контакты, ссылки).</i>\n\n"
        f"<b>3. Премодерация записок:</b> {mod_icon} <b>{mod_status}</b>\n"
        f"• <i>Каждый вопрос подопечному или ответ Санте сначала отправляется администраторам на проверку.</i>\n\n"
        f"<b>4. Анонимный чат «Санта — Подопечный»:</b> {chat_icon} <b>{chat_status}</b>\n"
        f"• <i>Позволяет участникам уточнять детали подарка через бота без раскрытия своей личности.</i>\n\n"
        f"{E_STATS} <b>Активность записок:</b>\n"
        f"<blockquote>• Всего отправлено: <b>{stats['sent']}</b>\n"
        f"• Одобрено админом: <b>{stats['approved']}</b>\n"
        f"• Отклонено: <b>{stats['rejected']}</b></blockquote>\n\n"
        f"{E_INFO} <i>Нажимайте на кнопки ниже для мгновенного переключения настроек:</i>"
    )
    
    await callback.message.edit_text(
        text,
        reply_markup=get_admin_anonymity_keyboard(
            anonymity_mode=mode,
            filter_enabled=is_filter,
            moderation_enabled=is_mod,
            chat_enabled=is_chat
        ),
        parse_mode="HTML"
    )

@admin_router.callback_query(F.data == "admin_anon_mode_cycle")
async def admin_anon_mode_cycle_handler(callback: CallbackQuery, state: FSMContext):
    """Переключение режима раскрытия подопечного"""
    new_mode = await db.cycle_anonymity_mode()
    mode_titles = {
        "code": "Строгий код подарка",
        "name": "По имени (Классический)",
        "gender": "По полу (Парню/Девушке)"
    }
    await _render_anonymity_menu(callback)
    await callback.answer(f"Режим изменен: {mode_titles.get(new_mode, new_mode)}!", show_alert=True)

@admin_router.callback_query(F.data == "admin_toggle_filter")
async def admin_toggle_filter_handler(callback: CallbackQuery, state: FSMContext):
    """Переключение автофильтра стоп-слов"""
    new_val = await db.toggle_filter()
    status_str = "ВКЛЮЧЕН" if new_val else "ВЫКЛЮЧЕН"
    await _render_anonymity_menu(callback)
    await callback.answer(f"Автофильтр деанонимизации: {status_str}!", show_alert=True)

@admin_router.callback_query(F.data == "admin_toggle_chat")
async def admin_toggle_chat_handler(callback: CallbackQuery, state: FSMContext):
    """Переключение работы анонимного чата"""
    new_val = await db.toggle_chat()
    status_str = "ВКЛЮЧЕН" if new_val else "ВЫКЛЮЧЕН"
    await _render_anonymity_menu(callback)
    await callback.answer(f"Анонимный чат: {status_str}!", show_alert=True)

@admin_router.callback_query(F.data == "admin_toggle_moderation")
async def admin_toggle_moderation_handler(callback: CallbackQuery, state: FSMContext):
    """Переключение премодерации записок"""
    new_val = await db.toggle_moderation()
    status_str = "ВКЛЮЧЕНА" if new_val else "ВЫКЛЮЧЕНА"
    await _render_anonymity_menu(callback)
    await callback.answer(f"Премодерация записок: {status_str}!", show_alert=True)

@admin_router.callback_query(F.data == "admin_set_deadline")
async def admin_set_deadline_menu(callback: CallbackQuery, state: FSMContext):
    """Установка дедлайна регистрации"""
    current_deadline = await db.get_registration_deadline()
    current_year = datetime.datetime.now().year
    await callback.message.edit_text(
        f"{E_CALENDAR} <b>Изменение дедлайна регистрации</b>\n\n"
        f"Текущий дедлайн: <b>{current_deadline.strftime('%d.%m.%Y %H:%M')}</b>\n\n"
        f"Введите новую дату в формате ДД.ММ.ГГГГ (например, 25.12.{current_year}):",
        reply_markup=get_back_keyboard("admin_settings"),
        parse_mode="HTML"
    )
    await state.set_state(AdminSetDeadline.entering_date)
    await callback.answer()

@admin_router.message(AdminSetDeadline.entering_date)
async def admin_set_deadline_date(message: Message, state: FSMContext):
    """Обработка ввода даты дедлайна"""
    date_str = (message.text or "").strip()
    try:
        parts = date_str.split('.')
        if len(parts) != 3 or len(parts[2]) != 4:
            raise ValueError("invalid date format")
        day, month, year = map(int, parts)
        date = datetime.datetime(year, month, day)
        await state.update_data(date=date)
        await message.answer(
            f"{E_CALENDAR} Дата сохранена: <b>{date.strftime('%d.%m.%Y')}</b>\n\n"
            f"Теперь введите время в формате ЧЧ:ММ (например, 23:59):",
            reply_markup=get_back_keyboard("admin_set_deadline"),
            parse_mode="HTML"
        )
        await state.set_state(AdminSetDeadline.entering_time)
    except ValueError:
        await message.answer(f"{E_CROSS} Неверный формат даты. Введите дату в формате ДД.ММ.ГГГГ", parse_mode="HTML")

@admin_router.message(AdminSetDeadline.entering_time)
async def admin_set_deadline_time(message: Message, state: FSMContext):
    """Обработка ввода времени дедлайна"""
    time_str = (message.text or "").strip()
    try:
        state_data = await state.get_data()
        date = state_data["date"]
        hour, minute = map(int, time_str.split(':'))
        deadline = datetime.datetime(date.year, date.month, date.day, hour, minute)
        
        if deadline < datetime.datetime.now():
            await message.answer(f"{E_CROSS} Дедлайн должен быть в будущем!", parse_mode="HTML")
            return
        
        await db.set_registration_deadline(deadline)
        await message.answer(
            f"{E_CHECK} <b>Дедлайн успешно изменен!</b>\n\n{E_CALENDAR} Новый дедлайн: <b>{deadline.strftime('%d.%m.%Y %H:%M')}</b>",
            parse_mode="HTML"
        )
        await state.clear()
        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_settings")
        await message.answer("Выберите действие:", reply_markup=keyboard.as_markup())
    except ValueError:
        await message.answer(f"{E_CROSS} Неверный формат времени. Введите время в формате ЧЧ:ММ", parse_mode="HTML")

@admin_router.callback_query(F.data == "admin_distribution_menu")
async def admin_distribution_menu(callback: CallbackQuery, state: FSMContext):
    """Меню управления распределением подарков"""
    await state.clear()
    distribution_status = await db.get_distribution_status()
    count = await db.get_participants_count()
    total_participants = await db.get_total_participants()
    is_distributed = await db.is_distribution_done()
    is_revealed = await db.is_reveal_done()
    
    reveal_status_str = "Да" if is_revealed else "Ожидает финала"
    text = (
        f"{E_DICE} <b>Управление распределением</b>\n\n"
        f"{E_USERS} Зарегистрировано: <b>{count}/{total_participants}</b> участников\n"
        f"{E_GIFT} Статус: <i>{distribution_status}</i>\n"
        f"• Финал игры (раскрытие): <b>{reveal_status_str}</b>\n\n"
        f"Выберите действие:"
    )
    await callback.message.edit_text(text, reply_markup=get_admin_distribution_keyboard(is_distributed=is_distributed, is_revealed=is_revealed), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_distribute_confirm")
async def admin_distribute_confirm(callback: CallbackQuery):
    """Подтверждение автоматического распределения"""
    can_distribute, message_text = await db.can_perform_auto_distribution()
    if not can_distribute:
        keyboard = InlineKeyboardBuilder()
        keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
        await callback.message.edit_text(message_text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
        await callback.answer()
        return

    count = await db.get_participants_count()
    total_participants = await db.get_total_participants()
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Запустить распределение", icon_custom_emoji_id=emoji_id("party"), callback_data="admin_distribute")
    keyboard.button(text="Отмена", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
    keyboard.adjust(1)
    
    text = (
        f"{E_WARNING} <b>Подтверждение распределения</b>\n\n"
        f"{E_USERS} Будут распределены: <b>{count} из {total_participants}</b> участников.\n\n"
        f"После распределения каждый участник мгновенно получит уведомление со своим подопечным!\n\n"
        f"Вы действительно хотите запустить распределение прямо сейчас?"
    )
    await callback.message.edit_text(text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_distribution_status")
async def admin_distribution_status(callback: CallbackQuery):
    """Детальный статус распределения"""
    distribution_status = await db.get_distribution_status()
    users = await db.get_all_users()
    is_done = await db.is_distribution_done()
    remaining_givers, remaining_receivers = await db.get_remaining_users_for_distribution()
    
    text = (
        f"{E_STATS} <b>Детальный статус распределения</b>\n\n"
        f"• Текущее состояние: <i>{distribution_status}</i>\n"
        f"• Зарегистрировано участников: <b>{len(users)}</b>\n"
        f"• Распределение завершено: {'<b>Да</b>' if is_done else '<b>Нет</b>'}\n"
        f"• Осталось назначить дарителей: <b>{len(remaining_givers)}</b>\n"
        f"• Осталось получателей без подарка: <b>{len(remaining_receivers)}</b>"
    )
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
    await callback.message.edit_text(text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_broadcasts_menu")
async def admin_broadcasts_menu(callback: CallbackQuery, state: FSMContext):
    """Меню рассылок и уведомлений"""
    await state.clear()
    allowed_users = await db.get_allowed_users()
    registered_count = await db.get_participants_count()
    unregistered_count = len(allowed_users) - registered_count
    
    text = (
        f"{E_MEGAPHONE} <b>Центр рассылок и уведомлений</b>\n\n"
        f"• Зарегистрированных участников: <b>{registered_count}</b>\n"
        f"• Всего в списке доступа: <b>{len(allowed_users)}</b>\n"
        f"• Еще не зарегистрировались: <b>{max(0, unregistered_count)}</b>\n\n"
        f"Выберите тип сообщения или рассылки:"
    )
    await _safe_edit_or_replace(callback, text, reply_markup=get_admin_broadcasts_keyboard())
    await callback.answer()

@admin_router.callback_query(F.data == "admin_distribute")
async def admin_distribute(callback: CallbackQuery, bot: Bot):
    """Запуск автоматического распределения"""
    can_distribute, message_text = await db.can_perform_auto_distribution()
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
    
    if not can_distribute:
        await callback.message.edit_text(message_text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
        await callback.answer()
        return
    
    count = await db.get_participants_count()
    total_participants = await db.get_total_participants()
    if count < total_participants:
        await callback.message.edit_text(
            f"{E_CROSS} <b>Недостаточно участников!</b>\nЗарегистрировано: <b>{count}/{total_participants}</b>",
            reply_markup=keyboard.as_markup(),
            parse_mode="HTML"
        )
        await callback.answer()
        return
    
    success = await db.make_distribution()
    if success:
        await callback.message.edit_text(
            f"{E_CHECK} <b>Автоматическое распределение выполнено успешно!</b>\nВсе участники получат информацию о том, кому дарить.",
            reply_markup=keyboard.as_markup(),
            parse_mode="HTML"
        )
        await notify_all_participants(bot, db)
    else:
        await callback.message.edit_text(
            f"{E_WARNING} <b>Автоматическое распределение не выполнено.</b> "
            f"Проверьте количество участников и список исключений пар (возможно, запреты не позволяют составить полный круг).",
            reply_markup=keyboard.as_markup(),
            parse_mode="HTML"
        )
    await callback.answer()

@admin_router.callback_query(F.data == "admin_manual_distribute")
async def admin_manual_distribute_menu(callback: CallbackQuery, state: FSMContext):
    """Меню ручного распределения"""
    if await db.is_distribution_done():
        await callback.message.edit_text(f"{E_CHECK} Все участники уже распределены!", reply_markup=get_admin_keyboard(), parse_mode="HTML")
        await callback.answer()
        return
    
    users = await db.get_all_users()
    if not users:
        await callback.message.edit_text(f"{E_CROSS} Нет зарегистрированных пользователей", reply_markup=get_back_keyboard("admin_panel"), parse_mode="HTML")
        await callback.answer()
        return
    
    available_givers = {uid: u for uid, u in users.items() if not u.get('gift_to_user_id')}
    remaining_givers, remaining_receivers = await db.get_remaining_users_for_distribution()
    
    if not available_givers:
        if remaining_receivers:
            await callback.message.edit_text(
                f"{E_WARNING} Все пользователи уже являются дарителями, но есть <b>{len(remaining_receivers)}</b> получателей без дарителей.\n"
                f"Хотите выполнить авто-распределение для оставшихся?",
                reply_markup=get_distribution_confirmation_keyboard(),
                parse_mode="HTML"
            )
        else:
            await callback.message.edit_text(f"{E_CHECK} Все пользователи уже распределены!", reply_markup=get_admin_keyboard(), parse_mode="HTML")
        await callback.answer()
        return
    
    status_text = (
        f"{E_PUZZLE} <b>Ручное распределение</b>\n\n"
        f"{E_STATS} <b>Статистика:</b>\n"
        f"• Всего участников: <b>{len(users)}</b>\n"
        f"• Осталось дарителей: <b>{len(available_givers)}</b>\n"
        f"• Осталось получателей: <b>{len(remaining_receivers)}</b>\n\n"
        "Выберите дарителя (кто будет дарить подарок):"
    )
    await callback.message.edit_text(status_text, reply_markup=get_users_keyboard(available_givers, "giver_", page=0), parse_mode="HTML")
    await state.set_state(AdminManualDistribution.selecting_giver)
    await state.update_data(users=users, available_givers=available_givers)
    await callback.answer()

@admin_router.callback_query(AdminManualDistribution.selecting_giver, F.data.startswith("giver_page_"))
async def admin_manual_distribute_giver_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация списка дарителей при ручном распределении"""
    page = int(callback.data.replace("giver_page_", ""))
    state_data = await state.get_data()
    available_givers = state_data.get("available_givers", {})
    await callback.message.edit_reply_markup(reply_markup=get_users_keyboard(available_givers, "giver_", page=page))
    await callback.answer()

@admin_router.callback_query(AdminManualDistribution.selecting_giver, F.data.startswith("giver_"))
async def admin_manual_distribute_select_giver(callback: CallbackQuery, state: FSMContext):
    """Выбор дарителя для ручного распределения"""
    giver_id_str = callback.data.replace("giver_", "")
    giver_id = int(giver_id_str)
    await state.update_data(giver_id=giver_id)
    
    state_data = await state.get_data()
    users = state_data.get("users", {})
    
    exclusions = set(await db.get_pair_exclusions())
    available_receivers = {}
    for uid, udata in users.items():
        if uid == giver_id_str:
            continue
        is_receiving = any(other.get('gift_to_user_id') == int(uid) for other in users.values())
        if not is_receiving and (giver_id, int(uid)) not in exclusions:
            available_receivers[uid] = udata
    
    giver_data = users.get(giver_id_str, {})
    giver_name = html.escape(giver_data.get("display_name") or giver_data.get("username") or f"ID {giver_id}", quote=False)
    
    if not available_receivers:
        await callback.message.edit_text(
            f"{E_CROSS} Нет доступных получателей для <b>{giver_name}</b> (с учётом исключений).",
            reply_markup=get_back_keyboard("admin_manual_distribute"),
            parse_mode="HTML"
        )
        await callback.answer()
        return
    
    await state.update_data(available_receivers=available_receivers)
    await callback.message.edit_text(
        f"{E_PUZZLE} <b>Ручное распределение</b>\n\nДаритель: <b>{giver_name}</b> (<code>ID: {giver_id}</code>)\n\nВыберите получателя:",
        reply_markup=get_users_keyboard(available_receivers, "receiver_", page=0),
        parse_mode="HTML"
    )
    await state.set_state(AdminManualDistribution.selecting_receiver)
    await callback.answer()

@admin_router.callback_query(AdminManualDistribution.selecting_receiver, F.data.startswith("receiver_page_"))
async def admin_manual_distribute_receiver_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация списка получателей при ручном распределении"""
    page = int(callback.data.replace("receiver_page_", ""))
    state_data = await state.get_data()
    available_receivers = state_data.get("available_receivers", {})
    await callback.message.edit_reply_markup(reply_markup=get_users_keyboard(available_receivers, "receiver_", page=page))
    await callback.answer()

@admin_router.callback_query(F.data == "confirm_mixed_distribution")
async def confirm_mixed_distribution(callback: CallbackQuery, state: FSMContext, bot: Bot):
    """Подтверждение смешанного распределения"""
    await state.clear()
    success = await db.make_distribution()
    if success:
        await callback.message.edit_text(
            f"{E_CHECK} <b>Смешанное распределение выполнено успешно!</b>\nОставшиеся участники распределены автоматически.",
            reply_markup=get_admin_keyboard(),
            parse_mode="HTML"
        )
        await notify_all_participants(bot, db)
    else:
        await callback.message.edit_text(
            f"{E_WARNING} Не удалось выполнить автоматическое распределение для оставшихся.",
            reply_markup=get_admin_keyboard(),
            parse_mode="HTML"
        )
    await callback.answer()

@admin_router.callback_query(AdminManualDistribution.selecting_receiver, F.data.startswith("receiver_"))
async def admin_manual_distribute_select_receiver(callback: CallbackQuery, state: FSMContext, bot: Bot):
    """Выбор получателя и завершение ручного распределения"""
    receiver_id_str = callback.data.replace("receiver_", "")
    receiver_id = int(receiver_id_str)
    
    state_data = await state.get_data()
    giver_id = state_data.get("giver_id")
    users = state_data.get("users", {})
    
    giver_data = users.get(str(giver_id), {})
    receiver_data = users.get(receiver_id_str, {})
    
    giver_name = html.escape(giver_data.get("display_name") or giver_data.get("username") or f"ID {giver_id}", quote=False)
    receiver_name = html.escape(receiver_data.get("display_name") or receiver_data.get("username") or f"ID {receiver_id}", quote=False)
    
    success = await db.manual_distribution(giver_id, receiver_id)
    if success:
        if await db.is_distribution_done():
            await callback.message.edit_text(
                f"{E_CHECK} <b>Ручное распределение выполнено!</b>\n"
                f"• Даритель: <b>{giver_name}</b> → Получатель: <b>{receiver_name}</b>\n\n"
                f"{E_PARTY} <b>Все участники распределены!</b>",
                reply_markup=get_admin_keyboard(),
                parse_mode="HTML"
            )
            await notify_all_participants(bot, db)
        else:
            remaining_givers, remaining_receivers = await db.get_remaining_users_for_distribution()
            status_text = (
                f"{E_CHECK} <b>Распределение сохранено!</b>\n"
                f"• <b>{giver_name}</b> → <b>{receiver_name}</b>\n\n"
                f"{E_STATS} Осталось: Дарителей <b>{len(remaining_givers)}</b>, Получателей <b>{len(remaining_receivers)}</b>"
            )
            keyboard = InlineKeyboardBuilder()
            keyboard.button(text="Продолжить ручное распределение", icon_custom_emoji_id=emoji_id("puzzle"), callback_data="admin_manual_distribute")
            if len(remaining_givers) > 1:
                keyboard.button(text="Распределить оставшихся автоматически", icon_custom_emoji_id=emoji_id("dice"), callback_data="confirm_mixed_distribution")
            keyboard.button(text="В админ-панель", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_panel")
            keyboard.adjust(1)
            await callback.message.edit_text(status_text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
        
        # Отправляем уведомление дарителю (если еще не все распределены, иначе notify_all_participants уже уведомил всех)
        if not await db.is_distribution_done():
            receiver_wish = html.escape(receiver_data.get('wish', 'не указано'), quote=False)
            receiver_links = format_wish_links(receiver_data.get('wish_link', ''))
            mode = await db.get_anonymity_mode()
            rec_info = format_recipient_info_for_santa(receiver_data, mode)
            
            message = (
                f"{E_GIFT_STAR} <b>Ручное распределение Тайного Санты!</b>\n\n"
                f"{rec_info}"
                f"• Желание получателя: <i>«{receiver_wish}»</i>\n"
            )
            if receiver_links and receiver_links != "Нет ссылки":
                message += f"\n{E_LINK} Ссылки на подарки:\n{receiver_links}\n"
            message += f"\n{E_MONEY} Бюджет: до <b>{GIFT_BUDGET} рублей</b>\n\n{E_SPARKLES} С наступающим Новым Годом!"
            
            notif_kb = InlineKeyboardBuilder()
            notif_kb.button(text="Спросить подопечного анонимно", callback_data="ask_receiver", icon_custom_emoji_id=emoji_id("new_message"))
            notif_kb.button(text="Моя анкета", callback_data="myinfo", icon_custom_emoji_id=emoji_id("gift"))
            notif_kb.adjust(1)
            
            await send_message_safe(bot, giver_id, message, reply_markup=notif_kb.as_markup(), parse_mode="HTML")
    else:
        await callback.message.edit_text(f"{E_CROSS} Ошибка ручного распределения", reply_markup=get_admin_keyboard(), parse_mode="HTML")
    
    await state.clear()
    await callback.answer()

@admin_router.callback_query(F.data == "admin_reset_distribution_confirm")
async def admin_reset_distribution_confirm(callback: CallbackQuery):
    """Запрос подтверждения сброса распределения"""
    if not await db.is_distribution_started():
        await callback.answer("Распределение ещё не проводилось.", show_alert=True)
        return

    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Да, сбросить распределение", icon_custom_emoji_id=emoji_id("trash"), callback_data="admin_reset_distribution")
    keyboard.button(text="Отмена", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
    keyboard.adjust(1)
    await callback.message.edit_text(
        f"{E_WARNING} <b>Подтверждение сброса распределения</b>\n\n"
        f"Все текущие пары, ручные назначения и очередь записок будут удалены.\n"
        f"Вы уверены, что хотите сбросить распределение?",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML",
    )
    await callback.answer()

@admin_router.callback_query(F.data == "admin_reset_distribution")
async def admin_reset_distribution(callback: CallbackQuery):
    """Сброс распределения"""
    if game_delivery_lock.locked():
        await callback.answer("Идёт отправка сообщений. Повторите сброс после её завершения.", show_alert=True)
        return
    async with game_delivery_lock:
        success = await db.reset_distribution()
    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Назад", icon_custom_emoji_id=emoji_id("back"), callback_data="admin_distribution_menu")
    
    if success:
        await callback.message.edit_text(f"{E_CHECK} Распределение успешно сброшено!", reply_markup=keyboard.as_markup(), parse_mode="HTML")
    else:
        await callback.message.edit_text(f"{E_CROSS} Не удалось сбросить распределение", reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()


# -------------------------------------------------------------
# Исключения пар при жеребьёвке
# -------------------------------------------------------------

async def _render_exclusions_menu(callback: CallbackQuery, state: FSMContext, page: int = 0):
    await state.clear()
    exclusions = await db.get_pair_exclusions()
    users_map = await db.get_all_users()
    text = (
        f"{E_BAN} <b>Исключения пар при жеребьёвке</b>\n\n"
        f"Здесь можно задать, кто кому <b>не может</b> дарить подарок "
        f"(например, пары, родственники или коллеги).\n\n"
        f"• Активных запретов: <b>{len(exclusions)}</b>\n"
    )
    if exclusions:
        text += "\n<i>Нажмите на пару ниже, чтобы удалить запрет:</i>"
    else:
        text += "\n<i>Список исключений пока пуст.</i>"

    await callback.message.edit_text(
        text,
        reply_markup=get_admin_exclusions_keyboard(exclusions, users_map, page=page),
        parse_mode="HTML"
    )
    await callback.answer()


@admin_router.callback_query(F.data == "admin_exclusions_menu")
async def admin_exclusions_menu(callback: CallbackQuery, state: FSMContext):
    """Меню управления исключениями пар"""
    await _render_exclusions_menu(callback, state, page=0)


@admin_router.callback_query(F.data.startswith("admin_excl_page_"))
async def admin_exclusions_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация списка исключений пар"""
    page = int(callback.data.replace("admin_excl_page_", ""))
    await _render_exclusions_menu(callback, state, page=page)


@admin_router.callback_query(F.data == "admin_excl_add")
async def admin_excl_add(callback: CallbackQuery, state: FSMContext):
    """Выбор первого участника для добавления исключения"""
    users = await db.get_all_users()
    if len(users) < 2:
        await callback.answer("Нужно минимум 2 зарегистрированных участника", show_alert=True)
        return
    await state.set_state(AdminPairExclusions.selecting_first)
    await state.update_data(excl_users=users)
    await callback.message.edit_text(
        f"{E_BAN} <b>Новое исключение пары (шаг 1/3)</b>\n\n"
        f"Выберите первого участника (дарителя):",
        reply_markup=get_users_keyboard(users, "excl_u1_", "admin_exclusions_menu", page=0),
        parse_mode="HTML"
    )
    await callback.answer()


@admin_router.callback_query(AdminPairExclusions.selecting_first, F.data.startswith("excl_u1_page_"))
async def admin_excl_first_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация выбора первого участника для исключения"""
    page = int(callback.data.replace("excl_u1_page_", ""))
    data = await state.get_data()
    users = data.get("excl_users") or await db.get_all_users()
    await callback.message.edit_reply_markup(
        reply_markup=get_users_keyboard(users, "excl_u1_", "admin_exclusions_menu", page=page)
    )
    await callback.answer()


@admin_router.callback_query(AdminPairExclusions.selecting_first, F.data.startswith("excl_u1_"))
async def admin_excl_select_first(callback: CallbackQuery, state: FSMContext):
    """Выбор второго участника для исключения"""
    u1_str = callback.data.replace("excl_u1_", "")
    u1 = int(u1_str)
    users = await db.get_all_users()
    other_users = {uid: udata for uid, udata in users.items() if uid != u1_str}
    if not other_users:
        await callback.answer("Нет других участников", show_alert=True)
        return

    u1_data = users.get(u1_str, {})
    u1_name = html.escape(u1_data.get("display_name") or u1_data.get("username") or f"ID {u1}", quote=False)
    await state.update_data(excl_u1=u1, excl_other_users=other_users)
    await state.set_state(AdminPairExclusions.selecting_second)
    await callback.message.edit_text(
        f"{E_BAN} <b>Новое исключение пары (шаг 2/3)</b>\n\n"
        f"• Первый участник: <b>{u1_name}</b>\n\n"
        f"Выберите второго участника:",
        reply_markup=get_users_keyboard(other_users, "excl_u2_", "admin_exclusions_menu", page=0),
        parse_mode="HTML"
    )
    await callback.answer()


@admin_router.callback_query(AdminPairExclusions.selecting_second, F.data.startswith("excl_u2_page_"))
async def admin_excl_second_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация выбора второго участника для исключения"""
    page = int(callback.data.replace("excl_u2_page_", ""))
    data = await state.get_data()
    other_users = data.get("excl_other_users", {})
    await callback.message.edit_reply_markup(
        reply_markup=get_users_keyboard(other_users, "excl_u2_", "admin_exclusions_menu", page=page)
    )
    await callback.answer()


@admin_router.callback_query(AdminPairExclusions.selecting_second, F.data.startswith("excl_u2_"))
async def admin_excl_select_second(callback: CallbackQuery, state: FSMContext):
    """Выбор направления исключения (взаимное или одностороннее)"""
    u2_str = callback.data.replace("excl_u2_", "")
    u2 = int(u2_str)
    data = await state.get_data()
    u1 = data.get("excl_u1")
    if not u1 or u1 == u2:
        await _render_exclusions_menu(callback, state)
        return

    users = await db.get_all_users()
    u1_data = users.get(str(u1), {})
    u2_data = users.get(u2_str, {})
    u1_name = html.escape(u1_data.get("display_name") or u1_data.get("username") or f"ID {u1}", quote=False)
    u2_name = html.escape(u2_data.get("display_name") or u2_data.get("username") or f"ID {u2}", quote=False)

    keyboard = InlineKeyboardBuilder()
    keyboard.button(
        text="Взаимно (оба не дарят друг другу)",
        callback_data=f"excl_save_mutual_{u1}_{u2}",
        icon_custom_emoji_id=emoji_id("ban"),
    )
    keyboard.button(
        text="Только первый не дарит второму",
        callback_data=f"excl_save_single_{u1}_{u2}",
        icon_custom_emoji_id=emoji_id("link_broken"),
    )
    keyboard.button(
        text="Отмена",
        callback_data="admin_exclusions_menu",
        icon_custom_emoji_id=emoji_id("cross"),
    )
    keyboard.adjust(1)

    await state.set_state(AdminPairExclusions.choosing_direction)
    await callback.message.edit_text(
        f"{E_BAN} <b>Новое исключение пары (шаг 3/3)</b>\n\n"
        f"• Участник 1: <b>{u1_name}</b>\n"
        f"• Участник 2: <b>{u2_name}</b>\n\n"
        f"Выберите тип ограничения:",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML"
    )
    await callback.answer()


@admin_router.callback_query(AdminPairExclusions.choosing_direction, F.data.startswith("excl_save_"))
async def admin_excl_save(callback: CallbackQuery, state: FSMContext):
    """Сохранение исключения пары"""
    parts = callback.data.split("_")
    # excl_save_<mutual|single>_<u1>_<u2>
    if len(parts) != 5:
        await _render_exclusions_menu(callback, state)
        return
    mode, u1_str, u2_str = parts[2], parts[3], parts[4]
    mutual = (mode == "mutual")
    await db.add_pair_exclusion(int(u1_str), int(u2_str), mutual=mutual)
    await _render_exclusions_menu(callback, state)


@admin_router.callback_query(F.data.startswith("admin_excl_del_"))
async def admin_excl_delete(callback: CallbackQuery, state: FSMContext):
    """Удаление конкретного исключения пары"""
    parts = callback.data.replace("admin_excl_del_", "").split("_")
    if len(parts) == 2:
        await db.remove_pair_exclusion(int(parts[0]), int(parts[1]), mutual=False)
    await _render_exclusions_menu(callback, state)


@admin_router.callback_query(F.data == "admin_excl_clear")
async def admin_excl_clear(callback: CallbackQuery, state: FSMContext):
    """Очистка всех исключений пар"""
    await db.clear_pair_exclusions()
    await _render_exclusions_menu(callback, state)

def _telegram_html_length(text: str) -> int:
    return len(html.unescape(re.sub(r"<[^>]*>", "", text)))


async def prepare_and_show_broadcast_preview(
    message: Message,
    state: FSMContext,
    recipient_ids: list,
    target_desc: str,
    header: str,
    cancel_callback: str,
    back_state
) -> bool:
    """Формирует и отправляет карточку предпросмотра рассылки администратору"""
    if message.photo:
        raw_html = message.html_caption or ""
        photo_id = message.photo[-1].file_id
    else:
        raw_html = message.html_text or ""
        photo_id = None

    if not raw_html and not photo_id:
        await message.answer(
            f"{E_WARNING} Пожалуйста, отправьте текст сообщения или фотографию с описанием.",
            parse_mode="HTML"
        )
        return False

    rendered_body = render_text_with_custom_emojis(raw_html)
    final_message_text = f"{header}\n\n{rendered_body}" if header and rendered_body else header or rendered_body

    limit = 1024 if photo_id else 4096
    text_length = _telegram_html_length(final_message_text)
    if text_length > limit:
        await message.answer(
            f"{E_CROSS} Сообщение вместе с заголовком слишком длинное ({text_length}/{limit} симв.). "
            "Пожалуйста, сократите текст.",
            parse_mode="HTML",
        )
        return False

    preview_id = uuid.uuid4().hex[:12]
    preview_heading = (
        f"{E_SEARCH} <b>Предпросмотр сообщения для получателей:</b>\n"
        f"<blockquote><b>Кому:</b> {target_desc} ({len(recipient_ids)} чел.)</blockquote>"
    )
    preview_text = f"{preview_heading}\n\n{final_message_text}"
    preview_kb = get_broadcast_preview_keyboard(preview_id)
    combined = _telegram_html_length(preview_text) <= limit
    body = preview_text if combined else final_message_text
    markup = preview_kb if combined else None

    if photo_id:
        await message.answer_photo(photo=photo_id, caption=body, reply_markup=markup, parse_mode="HTML")
    else:
        await message.answer(body, reply_markup=markup, parse_mode="HTML")
    if not combined:
        await message.answer(preview_heading, reply_markup=preview_kb, parse_mode="HTML")

    await state.update_data(
        broadcast_id=preview_id,
        broadcast_recipient_ids=recipient_ids,
        broadcast_final_text=final_message_text,
        broadcast_photo_id=photo_id,
        broadcast_target_desc=target_desc,
        broadcast_cancel_callback=cancel_callback,
        broadcast_back_state=back_state.state if back_state else None,
    )
    return True

@admin_router.callback_query(F.data == "admin_notify_all")
async def admin_notify_all_menu(callback: CallbackQuery, state: FSMContext):
    """Уведомление зарегистрированных участников"""
    users = await db.get_all_users()
    if not users:
        await callback.answer("Нет зарегистрированных участников", show_alert=True)
        return
        
    await callback.message.edit_text(
        f"{E_MEGAPHONE} <b>Рассылка зарегистрированным участникам</b>\n\n"
        f"Получателей: <b>{len(users)}</b> чел.\n\n"
        f"Отправьте текст сообщения или <b>фотографию с подписью</b>:\n\n"
        f"<blockquote>• Премиум эмодзи: выберите в клавиатуре или укажите шорткод (например, <code>:gift:</code>, <code>:party:</code>, <code>:star:</code>, <code>:bell:</code>)\n"
        f"• Форматирование: жирный, курсив, цитаты, спойлеры\n"
        f"• Перед отправкой будет доступен предпросмотр</blockquote>",
        reply_markup=get_back_keyboard("admin_broadcasts_menu"),
        parse_mode="HTML"
    )
    await state.clear()
    await state.set_state(AdminNotifyAll.entering_message)
    await callback.answer()

@admin_router.message(AdminNotifyAll.entering_message)
async def admin_notify_all_process(message: Message, state: FSMContext):
    """Предпросмотр сообщения для зарегистрированных участников"""
    users = await db.get_all_users()
    if not users:
        await message.answer(f"{E_CROSS} Нет зарегистрированных участников", parse_mode="HTML")
        await state.clear()
        return
    
    recipient_ids = [int(uid) for uid in users.keys()]
    if await prepare_and_show_broadcast_preview(
        message=message,
        state=state,
        recipient_ids=recipient_ids,
        target_desc="Все зарегистрированные участники",
        header=f"{E_MEGAPHONE} <b>Сообщение от организаторов Тайного Санты:</b>",
        cancel_callback="admin_broadcasts_menu",
        back_state=AdminNotifyAll.entering_message
    ):
        await state.set_state(AdminNotifyAll.confirming)

@admin_router.callback_query(F.data == "admin_notify_all_users")
async def admin_notify_all_users_menu(callback: CallbackQuery, state: FSMContext):
    """Уведомление всех пользователей из списка доступа"""
    allowed_users = await db.get_allowed_users()
    if not allowed_users:
        await callback.answer("Нет пользователей в списке доступа", show_alert=True)
        return
    
    await callback.message.edit_text(
        f"{E_BROADCAST} <b>Рассылка по списку доступа</b>\n\n"
        f"Получателей: <b>{len(allowed_users)}</b> чел. (включая незарегистрированных)\n\n"
        f"Отправьте текст сообщения или <b>фотографию с подписью</b>:\n\n"
        f"<blockquote>• Премиум эмодзи: выберите в клавиатуре или укажите шорткод (например, <code>:gift:</code>, <code>:party:</code>, <code>:star:</code>, <code>:bell:</code>)\n"
        f"• Форматирование: жирный, курсив, цитаты, спойлеры\n"
        f"• Перед отправкой будет доступен предпросмотр</blockquote>",
        reply_markup=get_back_keyboard("admin_broadcasts_menu"),
        parse_mode="HTML"
    )
    await state.clear()
    await state.set_state(AdminNotifyAllUsers.entering_message)
    await callback.answer()

@admin_router.message(AdminNotifyAllUsers.entering_message)
async def admin_notify_all_users_process(message: Message, state: FSMContext):
    """Предпросмотр сообщения для всех пользователей из списка доступа"""
    allowed_users = await db.get_allowed_users()
    if not allowed_users:
        await message.answer(f"{E_CROSS} Нет пользователей в списке доступа", parse_mode="HTML")
        await state.clear()
        return
    
    if await prepare_and_show_broadcast_preview(
        message=message,
        state=state,
        recipient_ids=allowed_users,
        target_desc="Все пользователи из списка доступа",
        header=f"{E_BROADCAST} <b>Сообщение от организаторов Тайного Санты:</b>",
        cancel_callback="admin_broadcasts_menu",
        back_state=AdminNotifyAllUsers.entering_message
    ):
        await state.set_state(AdminNotifyAllUsers.confirming)

@admin_router.callback_query(F.data == "admin_notify_selected")
async def admin_notify_selected_menu(callback: CallbackQuery, state: FSMContext):
    """Меню выбора пользователей для рассылки"""
    users = await db.get_all_users()
    allowed_users = await db.get_allowed_users()
    
    for uid in allowed_users:
        if str(uid) not in users:
            users[str(uid)] = {"username": "", "display_name": "", "registered": False}
    
    await state.clear()
    await state.update_data(selected_users=[], users=users, select_page=0)
    await _safe_edit_or_replace(
        callback,
        f"{E_MESSAGE} <b>Выберите пользователей для рассылки:</b>\n\n"
        f"Нажимайте на кнопки участников, чтобы отметить получателей:",
        reply_markup=get_multi_select_keyboard(users, [], "admin_broadcasts_menu", page=0),
    )
    await state.set_state(AdminNotifySelected.selecting_users)
    await callback.answer()

@admin_router.callback_query(AdminNotifySelected.selecting_users, F.data.startswith("select_page_"))
async def admin_notify_selected_page(callback: CallbackQuery, state: FSMContext):
    """Пагинация списка выбора получателей рассылки"""
    page = int(callback.data.replace("select_page_", ""))
    state_data = await state.get_data()
    selected_users = state_data.get("selected_users", [])
    users = state_data.get("users", {})
    await state.update_data(select_page=page)
    await callback.message.edit_reply_markup(
        reply_markup=get_multi_select_keyboard(users, selected_users, "admin_broadcasts_menu", page=page)
    )
    await callback.answer()

@admin_router.callback_query(AdminNotifySelected.selecting_users, F.data.startswith("select_"))
async def admin_notify_selected_toggle(callback: CallbackQuery, state: FSMContext):
    """Переключение выбора пользователя"""
    user_id_str = callback.data.replace("select_", "")
    state_data = await state.get_data()
    selected_users = state_data.get("selected_users", [])
    users = state_data.get("users", {})
    page = state_data.get("select_page", 0)
    
    if user_id_str in selected_users:
        selected_users.remove(user_id_str)
    else:
        selected_users.append(user_id_str)
    
    await state.update_data(selected_users=selected_users)
    await callback.message.edit_text(
        f"{E_MESSAGE} <b>Выберите пользователей для рассылки:</b>\n\n"
        f"{E_CHECK} Отмечено получателей: <b>{len(selected_users)}</b> чел.",
        reply_markup=get_multi_select_keyboard(users, selected_users, "admin_broadcasts_menu", page=page),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(AdminNotifySelected.selecting_users, F.data == "continue_with_selected")
async def admin_notify_selected_continue(callback: CallbackQuery, state: FSMContext):
    """Ввод сообщения для выбранных пользователей"""
    state_data = await state.get_data()
    selected_users = state_data.get("selected_users", [])
    if not selected_users:
        await callback.answer("Вы не выбрали ни одного пользователя", show_alert=True)
        return
    
    await callback.message.edit_text(
        f"{E_MESSAGE} <b>Рассылка выбранным участникам</b>\n\n"
        f"Получателей: <b>{len(selected_users)}</b> чел.\n\n"
        f"Отправьте текст сообщения или <b>фотографию с подписью</b>:\n\n"
        f"<blockquote>• Премиум эмодзи: выберите в клавиатуре или укажите шорткод (например, <code>:gift:</code>, <code>:party:</code>, <code>:star:</code>, <code>:bell:</code>)\n"
        f"• Форматирование: жирный, курсив, цитаты, спойлеры\n"
        f"• Перед отправкой будет доступен предпросмотр</blockquote>",
        reply_markup=get_back_keyboard("admin_notify_selected"),
        parse_mode="HTML"
    )
    await state.set_state(AdminNotifySelected.entering_message)
    await callback.answer()

@admin_router.message(AdminNotifySelected.entering_message)
async def admin_notify_selected_process(message: Message, state: FSMContext):
    """Предпросмотр сообщения для выбранных пользователей"""
    state_data = await state.get_data()
    selected_users = state_data.get("selected_users", [])
    if not selected_users:
        await message.answer(f"{E_CROSS} Список получателей пуст", parse_mode="HTML")
        await state.clear()
        return
    
    recipient_ids = [int(uid) for uid in selected_users]
    if await prepare_and_show_broadcast_preview(
        message=message,
        state=state,
        recipient_ids=recipient_ids,
        target_desc="Выбранные участники",
        header=f"{E_MESSAGE} <b>Сообщение от организаторов Тайного Санты:</b>",
        cancel_callback="admin_notify_selected",
        back_state=AdminNotifySelected.entering_message
    ):
        await state.set_state(AdminNotifySelected.confirming)

@admin_router.callback_query(F.data.startswith("broadcast_confirm_send"))
async def broadcast_confirm_send_handler(callback: CallbackQuery, state: FSMContext, bot: Bot):
    """Подтверждение и запуск отправки рассылки / личного сообщения"""
    state_data = await state.get_data()
    recipient_ids = state_data.get("broadcast_recipient_ids", [])
    final_text = state_data.get("broadcast_final_text", "")
    photo_id = state_data.get("broadcast_photo_id")
    cancel_callback = state_data.get("broadcast_cancel_callback", "admin_broadcasts_menu")

    preview_id = state_data.get("broadcast_id")
    if not preview_id or callback.data != f"broadcast_confirm_send_{preview_id}":
        await callback.answer("Данные рассылки устарели или сообщение уже отправляется.", show_alert=True)
        return
    if not recipient_ids or (not final_text and not photo_id):
        await callback.answer("Не найдены получатели или содержимое сообщения.", show_alert=True)
        return

    await callback.answer()
    status_msg = await callback.message.answer(
        f"{E_HOURGLASS} <b>Выполняется отправка сообщений...</b>\n\n"
        f"Получателей: <b>{len(recipient_ids)}</b> чел. Пожалуйста, подождите.",
        parse_mode="HTML"
    )

    await state.clear()
    success_count = 0
    fail_count = 0
    for uid in recipient_ids:
        success, _ = await send_message_safe(
            bot,
            uid,
            text=final_text,
            photo=photo_id,
            parse_mode="HTML"
        )
        if success:
            success_count += 1
        else:
            fail_count += 1
        await asyncio.sleep(0.05)

    keyboard = InlineKeyboardBuilder()
    if cancel_callback.startswith("admin_user_view_"):
        uid = cancel_callback.replace("admin_user_view_", "")
        keyboard.button(text="К карточке участника", callback_data=f"admin_user_view_{uid}", icon_custom_emoji_id=emoji_id("user"))
        keyboard.button(text="Список участников", callback_data="admin_users_list", icon_custom_emoji_id=emoji_id("users"))
        keyboard.adjust(1)
    else:
        keyboard.button(text="В центр рассылок", callback_data="admin_broadcasts_menu", icon_custom_emoji_id=emoji_id("back"))

    await status_msg.edit_text(
        f"{E_INFO} <b>Рассылка завершена.</b>\n\n"
        f"<blockquote>• Успешно доставлено: <b>{success_count}</b>\n"
        f"• Ошибок / заблокировали бота: <b>{fail_count}</b>\n"
        f"• Всего получателей: <b>{len(recipient_ids)}</b></blockquote>",
        reply_markup=keyboard.as_markup(),
        parse_mode="HTML"
    )

@admin_router.callback_query(F.data.startswith("broadcast_edit_text"))
async def broadcast_edit_text_handler(callback: CallbackQuery, state: FSMContext):
    """Возврат к редактированию текста/фото рассылки"""
    state_data = await state.get_data()
    back_state = state_data.get("broadcast_back_state")
    cancel_callback = state_data.get("broadcast_cancel_callback", "admin_broadcasts_menu")
    target_desc = state_data.get("broadcast_target_desc", "")

    preview_id = state_data.get("broadcast_id")
    if not preview_id or not back_state or callback.data != f"broadcast_edit_text_{preview_id}":
        await callback.answer("Данные рассылки устарели или не найдены", show_alert=True)
        return

    await state.update_data(broadcast_id=None)
    await state.set_state(back_state)

    await callback.message.answer(
        f"{E_EDIT} <b>Редактирование сообщения</b>\n\n"
        f"Кому: <b>{target_desc}</b>\n\n"
        f"Отправьте новый текст сообщения или фотографию с подписью:",
        reply_markup=get_back_keyboard(cancel_callback),
        parse_mode="HTML"
    )
    await callback.answer()

@admin_router.callback_query(F.data.startswith("broadcast_cancel_"))
async def broadcast_cancel_handler(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    preview_id = data.get("broadcast_id")
    if not preview_id or callback.data != f"broadcast_cancel_{preview_id}":
        await callback.answer("Предпросмотр устарел.", show_alert=True)
        return
    target = data["broadcast_cancel_callback"]
    await state.clear()
    await callback.answer("Отправка отменена.")
    await callback.message.answer(
        "Отправка отменена.", reply_markup=get_back_keyboard(target)
    )


@admin_router.callback_query(F.data == "admin_remind")
async def admin_remind(callback: CallbackQuery, bot: Bot):
    """Ручная отправка напоминаний незарегистрированным пользователям"""
    await callback.message.edit_text(f"{E_CLOCK} Отправка напоминаний незарегистрированным пользователям...", parse_mode="HTML")
    
    allowed_users = await db.get_allowed_users()
    total_participants = await db.get_total_participants()
    unregistered = await db.get_unregistered_users()
    now = datetime.datetime.now()
    registration_deadline = await db.get_registration_deadline()
    
    if now > registration_deadline:
        await callback.message.edit_text(f"{E_CROSS} Регистрация уже закрыта!", reply_markup=get_admin_broadcasts_keyboard(), parse_mode="HTML")
        await callback.answer()
        return
    
    if not unregistered:
        count = await db.get_participants_count()
        if count >= total_participants:
            msg = f"{E_PARTY} Все <b>{total_participants}</b> участников уже успешно зарегистрированы!"
        else:
            missing_count = total_participants - len(allowed_users)
            msg = (
                f"{E_INFO} Все пользователи из текущего списка доступа ({len(allowed_users)} чел.) уже зарегистрированы!\n\n"
                f"{E_WARNING} Боту некому отправлять напоминания, так как остальные <b>{missing_count}</b> участников ещё не добавлены в список доступа.\n\n"
                f"Добавьте их через раздел <b>«Управление участниками»</b> или попросите их зайти в бота и нажать <i>«Подать заявку на участие»</i>."
            )
        await callback.message.edit_text(msg, reply_markup=get_admin_broadcasts_keyboard(), parse_mode="HTML")
        await callback.answer()
        return
    
    msg = build_registration_reminder(registration_deadline, now)
    reminders_sent = 0
    for uid in unregistered:
        success, _ = await send_message_safe(bot, uid, msg, parse_mode="HTML")
        if success:
            await db.update_last_reminder(uid)
            reminders_sent += 1
        await asyncio.sleep(0.05)
    
    await callback.message.edit_text(
        f"{E_CHECK} <b>Напоминания отправлены!</b>\nОтправлено: <b>{reminders_sent}/{len(unregistered)}</b>",
        reply_markup=get_admin_broadcasts_keyboard(),
        parse_mode="HTML"
    )
    await callback.answer()

# -------------------------------------------------------------
# Премодерация анонимных записок администраторами
# -------------------------------------------------------------

@admin_router.callback_query(F.data.startswith("mod_appr_"))
async def admin_approve_note(callback: CallbackQuery, bot: Bot):
    """Одобрение анонимной записки администратором"""
    if game_delivery_lock.locked():
        await callback.answer("Идёт отправка сообщений. Попробуйте ещё раз.", show_alert=True)
        return
    async with game_delivery_lock:
        note_id = callback.data.replace("mod_appr_", "")
        note = await db.get_pending_note(note_id)

        if not note:
            await callback.answer("Эта записка уже была обработана другим администратором.", show_alert=True)
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

        sender_id = note["sender_id"]
        target_id = note["target_id"]
        note_type = note["note_type"]
        text_content = note["text"]
        escaped_text = html.escape(text_content, quote=False)

        admin_uname = callback.from_user.username
        admin_signature = f"@{admin_uname}" if admin_uname else html.escape(callback.from_user.first_name or "Админ", quote=False)

        if note_type == "question":
            receiver_text = (
                f"{E_GIFT} <b>Вам пришла анонимная записка от вашего Тайного Санты!</b>\n\n"
                f"<blockquote>«{escaped_text}»</blockquote>\n\n"
                f"{E_SPARKLES} <i>Вы можете ответить Санте анонимно, нажав кнопку ниже:</i>"
            )
            receiver_kb = InlineKeyboardBuilder()
            receiver_kb.button(
                text="Ответить Санте",
                callback_data="reply_santa",
                icon_custom_emoji_id=emoji_id("new_message")
            )
            receiver_kb.adjust(1)

            target_text, target_kb = receiver_text, receiver_kb
            delivered_text = f"{E_CHECK} Ваша записка доставлена подопечному."
        else:
            santa_text = (
                f"{E_MESSAGE} <b>Ответ от вашего подопечного!</b>\n\n"
                f"<blockquote>«{escaped_text}»</blockquote>\n\n"
                f"{E_SPARKLES} <i>Если хотите уточнить ещё что-то, вы можете задать новый вопрос:</i>"
            )
            santa_kb = InlineKeyboardBuilder()
            santa_kb.button(
                text="Задать ещё вопрос",
                callback_data="ask_receiver",
                icon_custom_emoji_id=emoji_id("new_message")
            )
            santa_kb.button(
                text="Моя анкета",
                callback_data="myinfo",
                icon_custom_emoji_id=emoji_id("gift")
            )
            santa_kb.adjust(1)

            target_text, target_kb = santa_text, santa_kb
            delivered_text = f"{E_CHECK} Ваш ответ доставлен Тайному Санте."

        success, _ = await send_message_safe(
            bot, target_id, target_text, reply_markup=target_kb.as_markup(), parse_mode="HTML"
        )
        if not success:
            await callback.answer("Доставка не удалась. Записка в очереди, можно повторить.", show_alert=True)
            return

        await db.finish_pending_note(note_id)
        await callback.answer("Записка успешно одобрена и доставлена!")
        await send_message_safe(bot, sender_id, delivered_text, parse_mode="HTML")
        status_suffix = f"\n\n{E_CHECK} <b>Одобрено администратором {admin_signature}</b>"
        try:
            new_text = callback.message.html_text + status_suffix
            await callback.message.edit_text(new_text, reply_markup=None, parse_mode="HTML")
        except Exception:
            pass


@admin_router.callback_query(F.data.startswith("mod_rejl_"))
async def admin_reject_note(callback: CallbackQuery, bot: Bot):
    """Отклонение анонимной записки администратором"""
    if game_delivery_lock.locked():
        await callback.answer("Идёт отправка сообщений. Попробуйте ещё раз.", show_alert=True)
        return
    note_id = callback.data.removeprefix("mod_rejl_")
    async with game_delivery_lock:
        note = await db.pop_pending_note(note_id)
    if not note:
        await callback.answer("Эта записка уже была обработана.", show_alert=True)
        try:
            await callback.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return

    sender_id = note["sender_id"]
    admin_uname = callback.from_user.username
    admin_signature = f"@{admin_uname}" if admin_uname else html.escape(callback.from_user.first_name or "Админ", quote=False)

    await send_message_safe(
        bot, sender_id,
        f"{E_CROSS} <b>Ваша записка была отклонена администратором.</b>\n\n"
        f"<i>Причина: вопрос нарушает правила анонимности или содержит некорректный текст. "
        f"Пожалуйста, задавайте вопросы только о пожеланиях к подарку (размер, цвет, хобби, аллергия).</i>",
        parse_mode="HTML"
    )
    await db.increment_notes_stat("rejected")

    try:
        new_text = callback.message.html_text + f"\n\n{E_CROSS} <b>Отклонено администратором {admin_signature}</b>"
        await callback.message.edit_text(new_text, reply_markup=None, parse_mode="HTML")
    except Exception:
        pass
    await callback.answer("Записка отклонена.")

# -------------------------------------------------------------
# Финал игры — «Раскрытие тайны Санты» (Grand Reveal)
# -------------------------------------------------------------

@admin_router.callback_query(F.data == "admin_reveal_confirm")
async def admin_reveal_confirm(callback: CallbackQuery):
    """Подтверждение финального раскрытия тайн Санты"""
    if not await db.is_distribution_done():
        await callback.answer("Распределение ещё не проведено!", show_alert=True)
        return

    if await db.is_reveal_done():
        await callback.answer("Тайна Санты уже была раскрыта ранее!", show_alert=True)
        return

    keyboard = InlineKeyboardBuilder()
    keyboard.button(text="Да, раскрыть тайну всем!", callback_data="admin_reveal_do", icon_custom_emoji_id=emoji_id("party"))
    keyboard.button(text="Отмена", callback_data="admin_distribution_menu", icon_custom_emoji_id=emoji_id("back"))
    keyboard.adjust(1)

    text = (
        f"{E_PARTY} <b>Финал игры: Раскрытие тайн Санты</b>\n\n"
        f"{E_WARNING} <b>Внимание!</b> Это действие завершает интригу игры.\n\n"
        f"Каждый участник получит персональное праздничное сообщение:\n"
        f"• Кто был его Тайным Сантой (имя и фамилия)\n"
        f"• Кому он дарил подарок (имя и фамилия)\n\n"
        f"Вы уверены, что подарки уже вручены и пора раскрыть карты?"
    )
    await callback.message.edit_text(text, reply_markup=keyboard.as_markup(), parse_mode="HTML")
    await callback.answer()

@admin_router.callback_query(F.data == "admin_reveal_do")
async def admin_reveal_do(callback: CallbackQuery, bot: Bot):
    """Выполнение рассылки раскрытия тайн Санты"""
    if game_delivery_lock.locked():
        await callback.answer("Идёт отправка сообщений. Попробуйте ещё раз.", show_alert=True)
        return
    async with game_delivery_lock:
        if not await db.is_distribution_done():
            await callback.answer("Распределение ещё не проведено!", show_alert=True)
            return
        if await db.is_reveal_done():
            await callback.answer("Тайна уже раскрыта!", show_alert=True)
            return

        await callback.answer("Начинаю отправку.")
        pairs = await db.get_distribution_pairs()

        santa_map = {}
        receiver_map = {}
        all_users = set()

        for p in pairs:
            giver_id = p["giver_id"]
            receiver_id = p["receiver_id"]
            all_users.add(giver_id)
            all_users.add(receiver_id)
            santa_map[receiver_id] = html.escape(str(p["giver_name"]), quote=False)
            receiver_map[giver_id] = (html.escape(str(p["receiver_name"]), quote=False), p["receiver_key"])

        delivered = await db.get_reveal_deliveries()
        remaining = all_users - delivered
        fail_count = 0

        for uid in sorted(remaining):
            santa_name = santa_map.get(uid, "Таинственный Санта")
            receiver_info = receiver_map.get(uid)
            if receiver_info:
                receiver_name, receiver_key = receiver_info
                rec_text = f"• А вы дарили подарок для: <b>{receiver_name}</b> (Код: <code>#{receiver_key}</code>)\n"
            else:
                rec_text = ""

            reveal_msg = (
                f"{E_PARTY} <b>ТАЙНА САНТЫ РАСКРЫТА!</b>\n\n"
                f"{E_GIFT} <b>Вашим Тайным Сантой был(а):</b>\n"
                f"{E_CROWN} <b>{santa_name}</b>!\n\n"
                f"{rec_text}\n"
                f"{E_SPARKLES} <i>Надеемся, подарки принесли вам море радости и новогоднего настроения!\n"
                f"Счастливого Нового Года!</i>"
            )

            ok, _ = await send_message_safe(bot, uid, reveal_msg, parse_mode="HTML")
            if ok:
                await db.record_reveal_delivery(uid)
                delivered.add(uid)
            else:
                fail_count += 1
            await asyncio.sleep(0.05)

        complete = all_users == delivered
        if complete:
            await db.set_reveal_done(True)
        keyboard = InlineKeyboardBuilder()
        if fail_count:
            keyboard.button(text="Повторить недоставленные", callback_data="admin_reveal_do", icon_custom_emoji_id=emoji_id("repeat"))
        keyboard.button(text="В админ-панель", callback_data="admin_panel", icon_custom_emoji_id=emoji_id("back"))
        keyboard.adjust(1)

        title = f"{E_CHECK} Тайна Санты раскрыта!" if complete else f"{E_WARNING} Раскрытие доставлено частично."
        await _safe_edit_or_replace(
            callback,
            f"<b>{title}</b>\n\n"
            f"• Доставлено всего: <b>{len(delivered)}/{len(all_users)}</b>\n"
            f"• Не доставлено: <b>{fail_count}</b>",
            reply_markup=keyboard.as_markup(),
        )
