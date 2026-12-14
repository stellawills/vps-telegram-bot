from aiogram.fsm.state import State, StatesGroup


class Provisioning(StatesGroup):
    country = State()
    region = State()
    image = State()
    plan = State()
    hostname = State()
    password = State()
    backups = State()
    private_ip = State()
    firewall = State()
    ssh_key = State()
    tags = State()
    review = State()

