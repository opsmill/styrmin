from styrmin_backend.actions import GlobalContext


def setup(context: GlobalContext) -> None:
    print("Executing setup user action...")


def update_password(context: GlobalContext, target_version: str) -> None:
    pass
