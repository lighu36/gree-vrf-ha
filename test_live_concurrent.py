"""Live test of the throttled client: simulate HA's first setup (11 units at once)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import time

PKG = Path(__file__).parent / "custom_components" / "gree_vrf"
sys.path.insert(0, str(PKG))

import api as api_mod  # noqa: E402
import protocol  # noqa: E402

BASE = "https://grih.gree.com"


async def main() -> int:
    import base64
    import hashlib
    import ssl

    import aiohttp
    import paho.mqtt.client as mqtt
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from datetime import UTC, datetime

    user, pwd = sys.argv[1], sys.argv[2]

    def md5(s):
        return hashlib.md5(s.encode()).hexdigest()

    def enc(d, k):
        pad = 16 - len(d) % 16
        e = Cipher(algorithms.AES(k), modes.ECB()).encryptor()
        return e.update(d + bytes([pad]) * pad) + e.finalize()

    def dec(d, k):
        x = Cipher(algorithms.AES(k), modes.ECB()).decryptor()
        o = x.update(d) + x.finalize()
        return o[: -o[-1]]

    async def post(session, ep, payload, signed):
        now = datetime.now(UTC)
        t = now.strftime("%Y-%m-%d %H:%M:%S")
        r = int(now.timestamp())
        body = {
            "api": {"appId": api_mod.APP_ID, "r": r, "t": t,
                    "vc": md5(f"{api_mod.APP_ID}_{api_mod.APP_HASH}_{t}_{r}")},
            "datVc": md5(f"{api_mod.APP_HASH}_" + "_".join(str(payload[k]) for k in signed)),
            **payload,
        }
        b64 = base64.b64encode(enc(json.dumps(body).encode(), api_mod.API_KEY)).decode()
        async with session.post(BASE + ep, data=b64,
                                headers={"Content-Type": "application/x-www-form-urlencoded",
                                         "Gaen1": "5ac2bdf935bcca70", "Charset": "utf-8"}) as resp:
            raw = await resp.json(content_type=None)
        return json.loads(dec(base64.b64decode(raw["enRes"]), api_mod.API_KEY))

    async with aiohttp.ClientSession() as session:
        now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
        psw = md5(md5(md5(pwd) + pwd) + now)
        r = await post(session, "/App/UserLoginV2",
                       {"psw": psw, "t": now, "user": user}, ["user", "psw", "t"])
        uid, token = int(r["uid"]), str(r["token"])
        homes = await post(session, "/App/GetHomes", {"token": token, "uid": uid}, ["token", "uid"])
        devs = {}
        for h in homes.get("home") or []:
            rooms = await post(session, "/App/GetDevsInRoomsOfHomeV2",
                               {"token": token, "homeId": h["id"], "uid": uid},
                               ["token", "uid", "homeId"])
            for room in rooms.get("rooms") or []:
                for d in room.get("devs") or []:
                    mac = str(d.get("mac", "")).strip().lower()
                    key = str(d.get("key", "")).strip()
                    if mac and len(key) == 16:
                        devs[mac] = {"name": d.get("devNoteName") or d.get("name") or mac,
                                     "key": key, "mid": str(d.get("mid"))}

    gws = {m: i for m, i in devs.items() if i["mid"] == "60"}
    units = {m: i for m, i in devs.items() if i["mid"] != "60"}

    # ---- MQTT with the same throttle the integration uses ----
    lock = threading_lock = None
    import threading

    lock = threading.Lock()
    connected = threading.Event()
    child_to_gw = {}
    pending: dict[str, asyncio.Future] = {}
    loop = asyncio.get_running_loop()

    c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                    client_id="app_" + __import__("secrets").token_hex(8),
                    protocol=mqtt.MQTTv311, clean_session=True)
    c.username_pw_set(str(uid), token)
    c.tls_set_context(ssl.create_default_context())

    def on_connect(cl, u, f, reason, props):
        if reason.is_failure:
            return
        topics = []
        for gw in gws:
            topics += [(f"response/{gw}/#", 1), (f"connect/{gw}", 1), (f"status/{gw}/#", 1)]
        cl.subscribe(topics)
        connected.set()

    def on_message(cl, u, msg):
        parts = msg.topic.split("/")
        gw = parts[1]
        key = protocol.GENERIC_KEY if parts[0] == "connect" else gws[gw]["key"].encode()
        try:
            env = json.loads(msg.payload)
            p = protocol.decrypt_pack(env["pack"], key)
        except Exception:  # noqa: BLE001
            return
        with lock:
            if parts[0] == "connect":
                for k in p.get("onlineSub") or []:
                    child_to_gw[k] = gw
            elif parts[0] == "response":
                fut = pending.pop(str(env.get("tcid")), None)
                if fut and not fut.done():
                    loop.call_soon_threadsafe(fut.set_result, p)

    c.on_connect = on_connect
    c.on_message = on_message
    c.connect_async("mqtt.gree.com", 1984, keepalive=60)
    c.loop_start()
    assert connected.wait(20)
    await asyncio.sleep(5)
    print(f"[topology] {len(child_to_gw)} 台内机已归属网关")

    sem = asyncio.Semaphore(3)
    ok = fail = 0

    async def query(mac, name):
        nonlocal ok, fail
        gw = child_to_gw[mac]
        env = json.loads(protocol.build_envelope(mac, uid, gws[gw]["key"].encode(),
                                                 protocol.status_payload(mac)))
        cid = env["cid"]
        fut = loop.create_future()
        pending[cid] = fut
        try:
            async with sem:
                c.publish(f"request/{gw}", json.dumps(env, separators=(",", ":")), qos=1)
                reply = await asyncio.wait_for(fut, 15)
            state = protocol.state_from_payload(reply)
            if state:
                ok += 1
                print(f"  OK   {name:<12} Pow={state.get('Pow')} Mod={state.get('Mod')} "
                      f"SetTem={state.get('SetTem')} 室温={protocol.offset_temperature(state.get('InTem'))}")
            else:
                fail += 1
                print(f"  EMPTY {name}")
        except TimeoutError:
            fail += 1
            print(f"  TIMEOUT {name}")
        finally:
            pending.pop(cid, None)

    print("\n== 模拟 HA 首次安装：11 台并发刷新（限流 3）==")
    t0 = time.time()
    await asyncio.gather(*(query(m, i["name"]) for m, i in units.items()))
    elapsed = time.time() - t0
    print(f"\n成功 {ok} 台，失败 {fail} 台，耗时 {elapsed:.1f}s")

    c.loop_stop()
    c.disconnect()
    return 0 if fail == 0 else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
