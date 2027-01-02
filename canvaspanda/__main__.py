"""The canvaspanda command. The app itself is cli.py."""

import sys

from . import __version__

USAGE = f"""CanvasPanda {__version__} - a homework assistant for Canvas

  canvaspanda            open CanvasPanda
  canvaspanda update     update to the newest version
  canvaspanda version    show the version
  canvaspanda model      choose the AI model
  canvaspanda provider   choose OpenRouter, or Llama on this computer
  canvaspanda key        show or change your Canvas token and OpenRouter key"""


def main() -> int:
    command = " ".join(sys.argv[1:]).lower()
    name, _, argument = command.partition(" ")
    # Imports wait until they are needed: Windows can't replace libraries that
    # are loaded, so `update` must not load the app's.
    if not command:
        from .cli import main as run

        return run()
    if command == "update":
        from .updater import update

        return update()
    if name == "model" or command in ("key", "provider"):
        from . import keys, provider

        try:
            if command == "provider" or (name == "model" and not provider.current()):
                provider.choose_provider()
            elif name == "model":
                provider.change_model(argument)
            else:
                keys.key_command(openrouter=provider.current() == provider.OPENROUTER)
        except (KeyboardInterrupt, EOFError):
            print("Stopped.")
        return 0
    if command == "install-launcher":  # used by install.ps1 and `update`
        from .updater import install_launcher

        return install_launcher()
    if command in ("version", "--version"):
        print(f"CanvasPanda {__version__}")
        return 0
    print(USAGE)
    return 0 if command in ("help", "--help", "-h") else 2


if __name__ == "__main__":
    sys.exit(main())
