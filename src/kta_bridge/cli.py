"""Command-line interface for kta-device-bridge."""

from __future__ import annotations

import argparse
import logging
import signal
import sys
import time
from pathlib import Path

from kta_bridge.client.erpnext import DryRunClient, ErpNextClient
from kta_bridge.config import BridgeConfig, load_config
from kta_bridge.drivers.gom80x import Gom80xDriver
from kta_bridge.drivers.mock_gom import InteractiveMockDriver
from kta_bridge.feedback.buzzer import ConsoleFeedback, GpioBuzzerFeedback
from kta_bridge.runner import BridgeRunner


def _decode_eol(eol_arg: str) -> str:
    if eol_arg.lower() == "crlf":
        return "\r\n"
    if eol_arg.lower() == "lf":
        return "\n"
    return eol_arg


def _cmd_probe(args: argparse.Namespace) -> int:
    eol = _decode_eol(args.eol)
    driver = Gom80xDriver(
        port=args.port,
        baudrate=args.baud,
        timeout_sec=args.timeout,
        eol=eol,
        query_cmd=args.cmd,
        overload_threshold_ohm=args.overload_threshold,
    )
    print(f"Probing {args.port} @ {args.baud} baud (cmd={args.cmd!r}, eol={args.eol})...")
    with driver:
        try:
            idn = driver.identify()
            print(f"*IDN? -> {idn}")
        except Exception as exc:
            print(f"*IDN? error: {exc}", file=sys.stderr)

        for idx in range(1, args.count + 1):
            try:
                reading = driver.read_resistance()
                status = "OL" if reading.is_overload else f"{reading.ohm:.6g} Ohm"
                print(f"[{idx:02d}/{args.count:02d}] raw={reading.raw!r} -> {status}")
            except Exception as exc:
                print(f"[{idx:02d}/{args.count:02d}] read error: {exc}", file=sys.stderr)
            if idx < args.count:
                time.sleep(args.interval)
    return 0


def _build_feedback(cfg: BridgeConfig):
    if cfg.feedback.mode == "gpio":
        return GpioBuzzerFeedback(
            pass_pin=cfg.feedback.pass_pin,
            fail_pin=cfg.feedback.fail_pin,
            buzzer_pin=cfg.feedback.buzzer_pin,
        )
    return ConsoleFeedback()


def _cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config) if args.config else BridgeConfig()
    if args.port:
        cfg.instrument.port = args.port

    if args.simulate:
        driver = InteractiveMockDriver()
        print(
            "Simülatör modu aktif. Ölçüm göndermek için Enter'a veya ohm değerini "
            "yazıp Enter'a basın (çıkmak için q)."
        )
    else:
        driver = Gom80xDriver(
            port=cfg.instrument.port,
            baudrate=cfg.instrument.baudrate,
            timeout_sec=cfg.instrument.timeout_sec,
            eol=cfg.instrument.eol,
            query_cmd=cfg.instrument.query_cmd,
            overload_threshold_ohm=cfg.instrument.overload_threshold_ohm,
        )

    if args.dry_run:
        transport = DryRunClient(
            max_channels=args.max_channels,
            min_ohm=args.min_ohm,
            max_ohm=args.max_ohm,
        )
        print(
            "Dry-Run modu aktif (ERPNext çağrısı yapılmaz, "
            f"limit={args.min_ohm}..{args.max_ohm} Ohm)."
        )
    else:
        if not cfg.erpnext.api_key or not cfg.erpnext.api_secret:
            print(
                "Hata: ERPNext api_key/api_secret eksik "
                "(config.yaml veya KTA_BRIDGE_API_KEY/SECRET ayarlayın).",
                file=sys.stderr,
            )
            return 2
        transport = ErpNextClient(
            base_url=cfg.erpnext.url,
            api_key=cfg.erpnext.api_key,
            api_secret=cfg.erpnext.api_secret,
            verify_ssl=cfg.erpnext.verify_ssl,
            timeout_sec=cfg.erpnext.request_timeout_sec,
        )

    runner = BridgeRunner(
        config=cfg,
        driver=driver,
        transport=transport,
        feedback=_build_feedback(cfg),
    )

    def _handle_signal(signum, _frame):
        logging.getLogger(__name__).info("Received signal %s; shutting down.", signum)
        runner.stop()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    runner.run_forever()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kta-bridge",
        description="GW Instek GOM-802/GOM-805 to ERPNext edge bridge CLI.",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging.")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)

    probe_p = subparsers.add_parser(
        "probe", help="Verify RS-232/USB cable and print live *IDN? / :READ? responses."
    )
    probe_p.add_argument("--port", required=True, help="Serial port (e.g. /dev/ttyUSB0 or COM3).")
    probe_p.add_argument("--baud", type=int, default=9600, help="Baud rate (default: 9600).")
    probe_p.add_argument("--cmd", default=":READ?", help="SCPI query command (default: :READ?).")
    probe_p.add_argument("--eol", default="lf", choices=["lf", "crlf"], help="Line terminator.")
    probe_p.add_argument("--timeout", type=float, default=1.0, help="Serial timeout in seconds.")
    probe_p.add_argument("--count", type=int, default=10, help="Number of readings to sample.")
    probe_p.add_argument("--interval", type=float, default=0.25, help="Delay between samples (s).")
    probe_p.add_argument(
        "--overload-threshold",
        type=float,
        default=1_000_000_000.0,
        help="Ohm threshold above which values are treated as OL.",
    )
    probe_p.set_defaults(func=_cmd_probe)

    run_p = subparsers.add_parser("run", help="Start the bridge polling and sync service.")
    run_p.add_argument("--config", type=Path, default=None, help="Path to config.yaml.")
    run_p.add_argument("--port", default=None, help="Override serial port from config.")
    run_p.add_argument(
        "--simulate",
        action="store_true",
        help="Use interactive stdin simulator instead of a physical serial port.",
    )
    run_p.add_argument(
        "--dry-run",
        action="store_true",
        help="Use in-memory mock ERPNext server instead of real HTTP calls.",
    )
    run_p.add_argument("--min-ohm", type=float, default=118.0, help="Dry-run lower Ohm limit.")
    run_p.add_argument("--max-ohm", type=float, default=126.0, help="Dry-run upper Ohm limit.")
    run_p.add_argument("--max-channels", type=int, default=100, help="Dry-run max channels.")
    run_p.set_defaults(func=_cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
