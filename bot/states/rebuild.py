from aiogram.fsm.state import State, StatesGroup


class Rebuild(StatesGroup):
    image = State()
    password = State()
    confirm = State()
