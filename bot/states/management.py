from aiogram.fsm.state import State, StatesGroup


class SnapshotState(StatesGroup):
    label = State()


class RenameState(StatesGroup):
    label = State()


class ResetPasswordState(StatesGroup):
    password = State()


class ServerSearchState(StatesGroup):
    query = State()


class FirewallCreateState(StatesGroup):
    name = State()


class TemplateState(StatesGroup):
    save_name = State()
    deploy_hostname = State()
    deploy_password = State()


class SSHKeyState(StatesGroup):
    label = State()
    ssh_key = State()
