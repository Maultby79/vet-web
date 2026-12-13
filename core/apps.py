from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self):
        from . import adminlog, twofactor  # noqa: F401  (connect the sign-in signals and the deploy check)
