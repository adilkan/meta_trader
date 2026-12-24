from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from database import Account, AccountStore
from paper import PaperController

router = Router()


class AddAccount(StatesGroup):
    login = State()
    server = State()
    password = State()
    terminal_path = State()


def menu():
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить аккаунт", callback_data="add")],
        [InlineKeyboardButton(text="📋 Список аккаунтов", callback_data="list")],
        [InlineKeyboardButton(text="🗑 Удалить аккаунт", callback_data="remove")],
    ])


@router.message(Command("start", "help", "cancel"))
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        "Демо MT5. Все сделки виртуальные.\n"
        "/run — новая серия XAUUSD\n/status — состояние и результат\n"
        "/pause — запретить новые входы\n/resume — разрешить входы\n"
        "/cancel — отменить ввод данных аккаунта",
        reply_markup=menu(),
    )


@router.message(Command("run", "status", "pause", "resume"))
async def paper_command(message: Message, store: AccountStore, paper: PaperController, command):
    await message.answer(await paper.command(command.command, store))


@router.callback_query(F.data == "add")
async def add(callback: CallbackQuery, state: FSMContext):
    await callback.answer()
    await state.clear()
    await state.set_state(AddAccount.login)
    await callback.message.answer("Введите числовой логин MT5. /cancel — отмена")


@router.message(AddAccount.login)
async def login(message: Message, state: FSMContext):
    try:
        value = int(message.text or "")
        if value <= 0:
            raise ValueError
    except ValueError:
        await message.answer("Логин должен быть положительным числом. Повторите ввод.")
        return
    await state.update_data(login=value)
    await state.set_state(AddAccount.server)
    await message.answer("Введите название сервера MT5.")


@router.message(AddAccount.server)
async def server(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Сервер не может быть пустым. Повторите ввод.")
        return
    await state.update_data(server=value)
    await state.set_state(AddAccount.password)
    await message.answer("Введите пароль MT5. Сообщение с паролем будет удалено после получения.")


@router.message(AddAccount.password)
async def password(message: Message, state: FSMContext):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Пароль не может быть пустым. Повторите ввод.")
        return
    await state.update_data(password=value)
    try:
        await message.delete()
    except TelegramBadRequest:
        await message.answer("Не удалось удалить сообщение с паролем из чата. Удалите его вручную.")
    await state.set_state(AddAccount.terminal_path)
    await message.answer("Введите путь к терминалу MT5 или отправьте - для пути по умолчанию.")


@router.message(AddAccount.terminal_path)
async def terminal_path(message: Message, state: FSMContext, store: AccountStore):
    value = (message.text or "").strip()
    if not value:
        await message.answer("Введите путь или - для пути по умолчанию.")
        return
    account = Account(**await state.get_data(), terminal_path=None if value == "-" else value)
    try:
        await store.add(account)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    await state.clear()
    await message.answer(f"Аккаунт {account.login} сохранён. Проверьте, что он демо, при запуске main.py.", reply_markup=menu())


@router.callback_query(F.data == "list")
async def list_accounts(callback: CallbackQuery, store: AccountStore):
    await callback.answer()
    accounts = await store.all()
    lines = [f"{a.login} @ {a.server}" for a in accounts.values()]
    await callback.message.answer("\n".join(lines) if lines else "Аккаунтов пока нет.", reply_markup=menu())


@router.callback_query(F.data == "remove")
async def remove_menu(callback: CallbackQuery, store: AccountStore):
    await callback.answer()
    accounts = await store.all()
    if not accounts:
        await callback.message.answer("Аккаунтов пока нет.", reply_markup=menu())
        return
    buttons = [[InlineKeyboardButton(text=str(a.login), callback_data=f"delete:{a.login}")] for a in accounts.values()]
    await callback.message.answer("Выберите аккаунт для удаления:", reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons))


@router.callback_query(F.data.startswith("delete:"))
async def delete(callback: CallbackQuery, store: AccountStore):
    login = int(callback.data.removeprefix("delete:"))
    try:
        await store.remove(login)
    except ValueError as exc:
        await callback.answer(str(exc), show_alert=True)
        return
    await callback.answer()
    await callback.message.answer(f"Аккаунт {login} удалён.", reply_markup=menu())
