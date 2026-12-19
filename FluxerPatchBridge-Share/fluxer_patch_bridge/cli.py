import argparse
from pathlib import Path

from .engine import apply, check, parse_developer_flags, rollback
from .openasar import install as install_slim, restore as restore_slim


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply reviewed Fluxer-compatible optimization patches")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "apply"):
        command = sub.add_parser(name)
        command.add_argument("--root", type=Path, required=True)
        command.add_argument(
            "--manifest",
            type=Path,
            default=Path("patches") / "manifest.json",
            help="patch manifest (default: patches\\manifest.json)",
        )
        if name == "apply":
            command.add_argument("--dry-run", action="store_true")
        command.add_argument(
            "--igpu",
            action="store_true",
            help="select integrated GPU (iGPU) instead of hardware GPU",
        )
        command.add_argument(
            "--hardware-gpu",
            action="store_true",
            help="select dedicated hardware GPU (default if neither specified)",
        )
        command.add_argument(
            "--encode",
            action="store_true",
            help="enable encoding support for patches",
        )
        command.add_argument(
            "--decode",
            action="store_true",
            help="enable decoding support for patches",
        )
    command = sub.add_parser("rollback")
    command.add_argument("--root", type=Path, required=True)
    command = sub.add_parser("openasar", help="build/install an OpenAsar-style slim app.asar")
    command.add_argument("--root", type=Path, required=True)
    command.add_argument("--dry-run", action="store_true", help="report the slim build without changing files")
    command.add_argument("--restore", action="store_true", help="put the original app.asar back from the slim-build backup")
    command.add_argument(
        "--igpu",
        action="store_true",
        help="select integrated GPU (iGPU) for slim build",
    )
    command.add_argument(
        "--hardware-gpu",
        action="store_true",
        help="select dedicated hardware GPU for slim build",
    )
    command.add_argument(
        "--encode",
        action="store_true",
        help="enable encoding support in slim build",
    )
    command.add_argument(
        "--decode",
        action="store_true",
        help="enable decoding support in slim build",
    )
    args = parser.parse_args()
    flags = parse_developer_flags(args)
    try:
        if args.command == "check":
            output = check(args.root, args.manifest, flags)
        elif args.command == "apply":
            output = apply(args.root, args.manifest, args.dry_run, flags)
        elif args.command == "openasar":
            output = [restore_slim(args.root)] if args.restore else install_slim(args.root, args.dry_run)
        else:
            output = [rollback(args.root)]
        print("\n".join(output) if isinstance(output, list) else output)
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        parser.error(str(error))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
