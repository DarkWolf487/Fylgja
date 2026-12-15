import sys

from fylgja.core.context import ApplicationContext


def main() -> int:
    try:
        context = ApplicationContext()
    except Exception as exc:
        print(f"Fylgja startup failed: {exc}", file=sys.stderr)
        return 1

    try:
        from fylgja.gui.main_window import FylgjaWindow
        window = FylgjaWindow(context)
        window.run()
        return 0
    except Exception as exc:
        print(f"Fylgja GUI failed: {exc}", file=sys.stderr)
        context.close()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
