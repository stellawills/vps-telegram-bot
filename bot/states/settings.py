from aiogram.fsm.state import State, StatesGroup


class UserSettings(StatesGroup):
    enter_linode_token = State()
    enter_do_token = State()
    enter_hetzner_token = State()
    enter_vultr_token = State()
