#!/usr/bin/env python3
"""
Gate 2 EXP-3 — Isolated Asterisk 22.12.0 ARI Stasis Mid-Call Bridge-Swap Rescue.

Spawns a temporary isolated `andrius/asterisk:22.12.0_debian-trixie` container on 127.0.0.1:18088
(zero edits to infra/, zero impact on live containers), anchors Caller legA + IP legB in a mixing
bridge, forcibly destroys legB to simulate sudden permanent IP loss, plays comfort tone on the
bridge, originates fallback legC into the exact same bridge, verifies legA NEVER hangs up, measures
exact millisecond rescue timings, and tears everything down cleanly.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import os
import secrets
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from aiohttp import BasicAuth, ClientSession, WSMsgType


ARI_PORT = 18088
CONTAINER_NAME = "callhelper-exp3-ari-temp"
IMAGE = "andrius/asterisk:22.12.0_debian-trixie"
APP = "exp3-continuity"


def write_temp_configs(cfg_dir: Path, ari_user: str, ari_pass: str) -> None:
    (cfg_dir / "http.conf").write_text(
        "[general]\nenabled=yes\nbindaddr=0.0.0.0\nbindport=8088\n"
    )
    (cfg_dir / "ari.conf").write_text(
        f"[general]\nenabled=yes\npretty=yes\nallowed_origins=*\n\n"
        f"[{ari_user}]\ntype=user\nread_only=no\npassword={ari_pass}\n"
    )
    (cfg_dir / "modules.conf").write_text(
        "[modules]\nautoload=yes\n"
        "noload => chan_alsa.so\nnoload => chan_oss.so\nnoload => res_config_ldap.so\n"
        "noload => res_config_pgsql.so\nnoload => cdr_pgsql.so\nnoload => cdr_custom.so\n"
    )
    (cfg_dir / "extensions.conf").write_text(
        "[general]\nstatic=yes\n\n"
        "[exp3]\n"
        "exten => caller,1,Answer()\n"
        " same => n,Stasis(exp3-continuity,legA)\n"
        " same => n,Hangup()\n"
        "exten => callee_ip,1,Answer()\n"
        " same => n,Stasis(exp3-continuity,legB)\n"
        " same => n,Hangup()\n"
        "exten => callee_fb,1,Answer()\n"
        " same => n,Wait(0.3)\n"
        " same => n,Stasis(exp3-continuity,legC)\n"
        " same => n,Hangup()\n"
        "exten => hold_sink,1,Answer()\n"
        " same => n,Playtones(440)\n"
        " same => n,Wait(20)\n"
        " same => n,Hangup()\n"
    )


async def wait_ari_ready(session: ClientSession, base: str, auth: BasicAuth, timeout: float = 20.0) -> None:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        try:
            async with session.get(f"{base}/ari/asterisk/info", auth=auth) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        await asyncio.sleep(0.4)
    raise TimeoutError("Ephemeral Asterisk ARI did not become ready")


async def run_experiment() -> int:
    print("=== EXP-3: Asterisk 22.12.0 ARI Stasis Mid-Call Bridge-Swap Rescue ===")
    print("Timestamp UTC:", datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ari_user = "exp3ari"
    ari_pass = secrets.token_urlsafe(18)
    cfg_dir = Path(tempfile.mkdtemp(prefix="exp3_ast_"))
    try:
        write_temp_configs(cfg_dir, ari_user, ari_pass)
        subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run(
            [
                "docker", "run", "-d", "--rm",
                "--name", CONTAINER_NAME,
                "-p", f"127.0.0.1:{ARI_PORT}:8088",
                "-v", f"{cfg_dir}/http.conf:/etc/asterisk/http.conf:ro",
                "-v", f"{cfg_dir}/ari.conf:/etc/asterisk/ari.conf:ro",
                "-v", f"{cfg_dir}/modules.conf:/etc/asterisk/modules.conf:ro",
                "-v", f"{cfg_dir}/extensions.conf:/etc/asterisk/extensions.conf:ro",
                IMAGE,
                "asterisk", "-f",
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )

        base = f"http://127.0.0.1:{ARI_PORT}"
        auth = BasicAuth(ari_user, ari_pass)
        events: list[dict] = []
        leg_ids: dict[str, str] = {}
        leg_events: dict[str, asyncio.Event] = {k: asyncio.Event() for k in ("legA", "legB", "legC")}
        playback_started = asyncio.Event()
        leg_b_destroyed = asyncio.Event()
        leg_a_destroyed = False
        ts: dict[str, float] = {}

        async with ClientSession() as session:
            await wait_ari_ready(session, base, auth)
            print("[PASS] Ephemeral Asterisk 22.12.0 ARI ready on 127.0.0.1:18088")

            ws = await session.ws_connect(f"ws://127.0.0.1:{ARI_PORT}/ari/events?app={APP}&api_key={ari_user}:{ari_pass}")

            async def reader():
                nonlocal leg_a_destroyed
                async for msg in ws:
                    if msg.type != WSMsgType.TEXT:
                        continue
                    ev = json.loads(msg.data)
                    etype = ev.get("type", "")
                    ch = ev.get("channel") or {}
                    ch_id = ch.get("id", "")
                    args = ev.get("args") or []
                    if etype in ("StasisStart", "ChannelEnteredBridge", "ChannelLeftBridge", "ChannelDestroyed", "PlaybackStarted", "ChannelStateChange"):
                        events.append({"t": round(time.perf_counter() * 1000, 1), "type": etype, "chan": ch_id, "state": ch.get("state"), "args": args})
                    if etype == "StasisStart" and args:
                        label = args[0]
                        if label in leg_events:
                            leg_ids[label] = ch_id
                            ts[f"{label}_stasis"] = time.perf_counter()
                            leg_events[label].set()
                    elif etype == "PlaybackStarted":
                        ts["hold_tone"] = time.perf_counter()
                        playback_started.set()
                    elif etype == "ChannelDestroyed":
                        if ch_id == leg_ids.get("legB"):
                            ts["legB_dead"] = time.perf_counter()
                            leg_b_destroyed.set()
                        if ch_id == leg_ids.get("legA"):
                            leg_a_destroyed = True

            rtask = asyncio.create_task(reader())
            try:
                # 1. Create mixing bridge
                async with session.post(f"{base}/ari/bridges", params={"type": "mixing", "name": "exp3-br"}, auth=auth) as r:
                    br = await r.json()
                    br_id = br["id"]
                print(f"[PASS] Created mixing bridge id={br_id}")

                # 2. Originate legA (Caller anchor) and legB (initial IP callee) into Stasis
                async with session.post(
                    f"{base}/ari/channels",
                    params={"endpoint": "Local/hold_sink@exp3", "app": APP, "appArgs": "legA", "channelId": "exp3-legA"},
                    auth=auth,
                ) as r:
                    assert r.status in (200, 201), await r.text()
                async with session.post(
                    f"{base}/ari/channels",
                    params={"endpoint": "Local/hold_sink@exp3", "app": APP, "appArgs": "legB", "channelId": "exp3-legB"},
                    auth=auth,
                ) as r:
                    assert r.status in (200, 201), await r.text()

                await asyncio.wait_for(leg_events["legA"].wait(), 6.0)
                await asyncio.wait_for(leg_events["legB"].wait(), 6.0)
                async with session.post(f"{base}/ari/bridges/{br_id}/addChannel", params={"channel": f"{leg_ids['legA']},{leg_ids['legB']}"}, auth=auth) as r:
                    assert r.status == 204, await r.text()
                print(f"[PASS] Initial bridge active: legA={leg_ids['legA']} <-> legB={leg_ids['legB']}")

                # Hold active call for 2.0s
                await asyncio.sleep(2.0)

                # 3. Simulate sudden permanent death of legB
                t_kill = time.perf_counter()
                async with session.delete(f"{base}/ari/channels/{leg_ids['legB']}", auth=auth) as r:
                    assert r.status == 204, await r.text()
                await asyncio.wait_for(leg_b_destroyed.wait(), 4.0)

                # 4. Play comfort/hold tone on bridge while originating fallback legC
                async with session.post(f"{base}/ari/bridges/{br_id}/play", params={"media": "tone:ring"}, auth=auth) as r:
                    pb = await r.json()
                    pb_id = pb.get("id")
                await asyncio.wait_for(playback_started.wait(), 4.0)

                async with session.post(
                    f"{base}/ari/channels",
                    params={"endpoint": "Local/hold_sink@exp3", "app": APP, "appArgs": "legC", "channelId": "exp3-legC"},
                    auth=auth,
                ) as r:
                    assert r.status in (200, 201), await r.text()
                await asyncio.wait_for(leg_events["legC"].wait(), 6.0)
                if pb_id:
                    await session.delete(f"{base}/ari/playbacks/{pb_id}", auth=auth)
                async with session.post(f"{base}/ari/bridges/{br_id}/addChannel", params={"channel": leg_ids["legC"]}, auth=auth) as r:
                    assert r.status == 204, await r.text()
                t_bridged = time.perf_counter()

                # Verify bridge state & legA survival
                await asyncio.sleep(1.0)
                async with session.get(f"{base}/ari/bridges/{br_id}", auth=auth) as r:
                    br_final = await r.json()
                async with session.get(f"{base}/ari/channels/{leg_ids['legA']}", auth=auth) as r:
                    leg_a_info = await r.json()

                hold_ms = (ts["hold_tone"] - t_kill) * 1000.0
                legc_up_ms = (ts["legC_stasis"] - t_kill) * 1000.0
                swap_ms = (t_bridged - t_kill) * 1000.0

                ok = (
                    not leg_a_destroyed
                    and leg_a_info.get("state") == "Up"
                    and set(br_final.get("channels", [])) == {leg_ids["legA"], leg_ids["legC"]}
                )
                print(f"[{'PASS' if ok else 'FAIL'}] Bridge rescue complete: legA_state={leg_a_info.get('state')} legA_destroyed={leg_a_destroyed} final_bridge_channels={br_final.get('channels')}")
                print(f"[METRICS] local_control_only (no PSTN ring delay): legB_kill->hold_tone={hold_ms:.1f}ms | legB_kill->legC_stasis={legc_up_ms:.1f}ms | legB_kill->legC_bridged={swap_ms:.1f}ms")
                print("[NOTE] Real PSTN rescue adds RTP silence detection (~2-4s) + carrier ring/answer latency (~3-6s) => ~5-10s total audible hold gap (zero-drop rescue, NOT seamless handover).")
                print(f"[EVENTS] Recorded {len(events)} ARI lifecycle events:")
                for ev in events:
                    print(" ", json.dumps(ev))

                # Clean teardown inside Asterisk
                for cid in (leg_ids.get("legA"), leg_ids.get("legC")):
                    if cid:
                        await session.delete(f"{base}/ari/channels/{cid}", auth=auth)
                await session.delete(f"{base}/ari/bridges/{br_id}", auth=auth)
                await asyncio.sleep(0.3)
                chans_out = subprocess.check_output(
                    ["docker", "exec", CONTAINER_NAME, "asterisk", "-rx", "core show channels count"], text=True
                ).strip()
                print(f"[CLEANUP] {chans_out.splitlines()[0]}")
                print(f"EXP3_OVERALL={'PASS' if ok else 'FAIL'}")
                return 0 if ok else 1
            finally:
                rtask.cancel()
                await ws.close()
    finally:
        subprocess.run(["docker", "rm", "-f", CONTAINER_NAME], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        shutil.rmtree(cfg_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(run_experiment()))
