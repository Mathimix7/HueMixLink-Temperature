#!/usr/bin/env python3
"""
PlatformIO custom upload script for one-shot HueMixLink Dev OTA flashing.

Requires Developer Mode to be enabled in HueMixLink Settings.
Posts firmware.bin directly to POST /api/ota/dev-flash for a single MAC
(never modifies local_firmwares.json or affects other devices) and streams
live OTA progress in the terminal.
"""
import argparse
import configparser
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

STATE_FILE = Path(__file__).resolve().parent / ".dev_ota_state.json"


def load_state() -> dict:
    try:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def http_get_json(url: str, timeout: float = 10.0) -> dict:
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_multipart(url: str, fields: dict, file_field: str, file_path: Path, timeout: float = 30.0) -> tuple[int, dict]:
    boundary = f"----HueMixLinkDevOTA{uuid.uuid4().hex}"
    chunks: list[bytes] = []

    for key, val in fields.items():
        if val is None or val == "":
            continue
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{key}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{val}\r\n".encode("utf-8"))

    file_bytes = file_path.read_bytes()
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{file_path.name}"\r\n'
        f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
    )
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))

    body = b"".join(chunks)
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body)),
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"success": False, "error": raw or str(err)}
        return err.code, payload


def normalize_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and not url.startswith(("http://", "https://")):
        url = "http://" + url
    return url


def prompt_input(message: str) -> str:
    # Trailing newline is required so PlatformIO's line-buffered runner flushes the prompt
    print(message, flush=True)
    return input().strip()


def resolve_server_url(cli_url: str, state: dict) -> str:
    url = cli_url or os.environ.get("HUEMIXLINK_URL", "")
    if not url:
        saved = state.get("server_url", "")
        if sys.stdin.isatty():
            prompt = f"HueMixLink URL [{saved}]: " if saved else "HueMixLink URL (e.g. http://192.168.1.10:5000): "
            entered = prompt_input(prompt)
            url = entered or saved
        else:
            url = saved
    url = normalize_url(url)
    if not url:
        print("[DEV-OTA] Error: HueMixLink server URL not set. Pass --url or set HUEMIXLINK_URL.", file=sys.stderr, flush=True)
        sys.exit(1)
    return url


def device_matches_type(dev: dict, expected_type: str) -> bool:
    if not expected_type:
        return True
    exp = expected_type.strip().lower()
    dev_type = (dev.get("type") or "").strip().lower()
    if dev_type == exp:
        return True
    platform = (dev.get("platform") or "").strip().lower()
    if dev_type == "lightstrip" and dev.get("model_id") is not None:
        return f"lightstrip_model{dev.get('model_id')}" == exp
    if platform and platform != "unknown":
        return f"{dev_type}_{platform}" == exp
    return exp.startswith(f"{dev_type}_")


def resolve_target_mac(cli_mac: str, server_url: str, expected_type: str, env_key: str, state: dict) -> str:
    mac = (cli_mac or os.environ.get("OTA_MAC", "")).strip()
    if mac.lower() in ("none", "auto"):
        mac = ""
    if mac:
        return mac.upper()

    last_macs = state.get("last_macs", {})
    last_mac = last_macs.get(env_key, "")

    matching_devices = []
    try:
        resp = http_get_json(f"{server_url}/api/ota/devices", timeout=5.0)
        if resp.get("success"):
            all_devices = resp.get("devices", [])
            matching_devices = [d for d in all_devices if device_matches_type(d, expected_type)]
    except Exception as exc:
        print(f"[DEV-OTA] Warning: could not fetch device list from {server_url} ({exc})", flush=True)

    if not sys.stdin.isatty():
        if last_mac:
            print(f"[DEV-OTA] Non-interactive terminal; reusing last MAC {last_mac}", flush=True)
            return last_mac.upper()
        print("[DEV-OTA] Error: no TTY to prompt for MAC. Pass --upload-port <MAC> or set OTA_MAC.", file=sys.stderr, flush=True)
        sys.exit(1)

    print("", flush=True)
    if matching_devices:
        print(f"[DEV-OTA] Matching devices ({expected_type or 'all'}):", flush=True)
        for idx, dev in enumerate(matching_devices, start=1):
            dmac = dev.get("mac_address", "?")
            name = dev.get("name", "Unnamed")
            ver = dev.get("version", "?")
            marker = " *" if last_mac and dmac.upper() == last_mac.upper() else ""
            print(f"  {idx}) {name:<24} {dmac}  (v{ver}){marker}", flush=True)
    else:
        print(f"[DEV-OTA] No matching devices listed for '{expected_type or 'all'}'. You can still enter a MAC directly.", flush=True)

    default_hint = f" [Enter = {last_mac}]" if last_mac else ""
    while True:
        choice = prompt_input(f"Select device # or enter MAC{default_hint}: ")
        if not choice:
            if last_mac:
                return last_mac.upper()
            continue
        if choice.isdigit() and matching_devices:
            idx = int(choice)
            if 1 <= idx <= len(matching_devices):
                return matching_devices[idx - 1]["mac_address"].upper()
            print(f"Invalid selection: enter 1-{len(matching_devices)} or a MAC address.", flush=True)
            continue
        return choice.upper()


def poll_ota_status(server_url: str, mac: str) -> int:
    encoded_mac = urllib.parse.quote(mac, safe="")
    status_url = f"{server_url}/api/ota/status/{encoded_mac}"
    last_state = ""
    last_reported_pct = -10.0
    print("[DEV-OTA] Waiting for device (double-tap reset button or wait for next wake)...", flush=True)

    while True:
        try:
            data = http_get_json(status_url, timeout=10.0)
        except KeyboardInterrupt:
            print("\n[DEV-OTA] Stopped watching (OTA session continues on HueMixLink server).", flush=True)
            return 0
        except Exception as exc:
            print(f"[DEV-OTA] Status poll error: {exc}", flush=True)
            time.sleep(2.0)
            continue

        if not data.get("has_session"):
            print("[DEV-OTA] No active OTA session found on server.", flush=True)
            return 1

        sess = data.get("session") or {}
        state = sess.get("state", "unknown")
        pct = float(sess.get("progress_percent", 0))
        sent = sess.get("chunks_sent", 0)
        total = sess.get("total_chunks", 0)
        kbps = float(sess.get("transfer_speed_kbps", 0))
        elapsed = float(sess.get("elapsed_seconds", 0))

        if state == "transferring":
            if state != last_state or pct >= last_reported_pct + 5.0 or pct >= 100.0:
                print(
                    f"[DEV-OTA] Transferring: {pct:5.1f}% ({sent}/{total} chunks, {kbps:.1f} KB/s, {elapsed:.0f}s)",
                    flush=True,
                )
                last_reported_pct = pct
                last_state = state
        elif state != last_state:
            print(f"[DEV-OTA] State: {state} ({elapsed:.0f}s)", flush=True)
            last_state = state

        if state == "complete":
            print(f"[DEV-OTA] SUCCESS: {mac} updated and rebooting!", flush=True)
            return 0
        if state in ("failed", "aborted"):
            reason = sess.get("failure_reason") or "unknown reason"
            print(f"[DEV-OTA] {state.upper()}: {reason}", file=sys.stderr, flush=True)
            return 1

        time.sleep(1.0)


def detect_firmware_version(env_name: str) -> str:
    """Extract -DFIRMWARE_VERSION from platformio.ini (following extends)."""
    ini_path = Path(__file__).resolve().parent / "platformio.ini"
    if not ini_path.exists():
        return ""
    cfg = configparser.ConfigParser(strict=False)
    cfg.read(ini_path)
    visited = set()
    section = f"env:{env_name}"
    while section and section not in visited and cfg.has_section(section):
        visited.add(section)
        flags = cfg.get(section, "build_flags", fallback="").replace("\n", " ")
        m = re.search(r"-DFIRMWARE_VERSION=[^\d]*(\d+\.\d+\.\d+)", flags)
        if m:
            return m.group(1)
        extends = cfg.get(section, "extends", fallback="").strip()
        section = extends if extends else ""
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Flash a single HueMixLink device via /api/ota/dev-flash")
    parser.add_argument("--firmware", required=True, help="Path to firmware.bin")
    parser.add_argument("--device-type", default="", help="Expected HueMixLink firmware device type key")
    parser.add_argument("--mac", default="", help="Target device MAC address (optional; prompts if omitted)")
    parser.add_argument("--url", default="", help="HueMixLink server base URL (or set HUEMIXLINK_URL)")
    parser.add_argument("--env", default="default", help="PlatformIO env name (used to remember last MAC)")
    parser.add_argument("--version", default="", help="Expected firmware version X.Y.Z (auto-read from platformio.ini)")
    parser.add_argument("--no-wait", action="store_true", help="Exit immediately after starting OTA without polling")
    args = parser.parse_args()

    fw_path = Path(args.firmware)
    if not fw_path.exists():
        print(f"[DEV-OTA] Error: firmware file not found: {fw_path}", file=sys.stderr, flush=True)
        return 1

    fw_version = args.version.strip() or detect_firmware_version(args.env)

    state = load_state()
    server_url = resolve_server_url(args.url, state)
    mac = resolve_target_mac(args.mac, server_url, args.device_type, args.env, state)

    state["server_url"] = server_url
    state.setdefault("last_macs", {})[args.env] = mac
    save_state(state)

    ver_note = f" (v{fw_version})" if fw_version else ""
    print(f"[DEV-OTA] Uploading {fw_path.name}{ver_note} ({fw_path.stat().st_size} B) -> {mac} via {server_url}/api/ota/dev-flash ...", flush=True)
    status_code, payload = http_post_multipart(
        f"{server_url}/api/ota/dev-flash",
        fields={
            "mac": mac,
            "expected_device_type": args.device_type,
            "version": fw_version,
        },
        file_field="file",
        file_path=fw_path,
    )

    if status_code >= 400 or not payload.get("success"):
        err_msg = payload.get("error") or f"HTTP {status_code}"
        print(f"[DEV-OTA] Rejected ({status_code}): {err_msg}", file=sys.stderr)
        return 1

    print(f"[DEV-OTA] {payload.get('message', 'OTA started')}", flush=True)
    if args.no_wait:
        return 0
    return poll_ota_status(server_url, payload.get("mac") or mac)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n[DEV-OTA] Cancelled.")
        sys.exit(130)
