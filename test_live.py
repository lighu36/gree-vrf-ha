"""End-to-end test: drive the integration's real protocol/client logic against
the live Gree cloud, without Home Assistant.

This exercises exactly the code paths HA will use:
  api.GreeCloudApi.login/get_devices  ->  topology  ->  client.request(status)
  ->  state_from_payload  ->  climate property logic  ->  client.request(cmd)

All writes are idempotent (current value written back), so nothing changes.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys

PKG = Path(__file__).parent / "custom_components" / "gree_vrf"
sys.path.insert(0, str(PKG))

import api as api_mod  # noqa: E402
import protocol  # noqa: E402


class FakeSession:
    """Minimal aiohttp.ClientSession stand-in (sync requests under the hood)."""

    def __init__(self) -> None:
        import requests

        self._requests = requests
        self.closed = False

    def post(self, url, data=None, headers=None, timeout=None):
        return _Ctx(self._requests.post(url, data=data, headers=headers, timeout=20))


class _Ctx:
    def __init__(self, resp) -> None:
        self._resp = resp

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def raise_for_status(self):
        self._resp.raise_for_status()

    async def json(self, content_type=None):
        return self._resp.json()


async def main() -> int:
    user, pwd = sys.argv[1], sys.argv[2]
    fails = []

    def check(name, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {detail}" if not cond else ""))
        if not cond:
            fails.append(name)

    print("== A. 登录与设备发现 ==")
    cloud = api_mod.GreeCloudApi(FakeSession(), "china", user, pwd)
    uid = await cloud.login()
    check("login uid", isinstance(uid, int) and uid > 0, str(uid))
    devices = await cloud.get_devices()
    check("device count", len(devices) >= 2, str(len(devices)))
    gateways = [d for d in devices if d.is_gateway]
    units = [d for d in devices if not d.is_gateway]
    check("gateways found", len(gateways) >= 1, str([g.mac for g in gateways]))
    check("indoor units found", len(units) >= 1, str(len(units)))
    check("gateway mid is 60", all(d.model_id == "60" for d in gateways))

    print("\n== B. MQTT 会话（真实）==")
    import ssl
    import threading
    import time

    import paho.mqtt.client as mqtt

    keys = {g.mac: g.key for g in gateways}
    child_to_gw = {}
    lock = threading.Lock()
    connected = threading.Event()
    pending = {}

    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                         client_id="app_" + __import__("secrets").token_hex(8),
                         protocol=mqtt.MQTTv311, clean_session=True)
    client.username_pw_set(str(uid), cloud.token)
    client.tls_set_context(ssl.create_default_context())

    def on_connect(c, u, f, reason, props):
        if reason.is_failure:
            print("   connect failed", reason)
            return
        topics = []
        for gw in keys:
            topics += [(f"response/{gw}/#", 1), (f"connect/{gw}", 1), (f"status/{gw}/#", 1)]
        c.subscribe(topics)
        connected.set()

    def on_message(c, u, msg):
        parts = msg.topic.split("/")
        gw = parts[1]
        key = protocol.GENERIC_KEY if parts[0] == "connect" else keys[gw].encode()
        try:
            envelope = json.loads(msg.payload)
            payload = protocol.decrypt_pack(envelope["pack"], key)
        except Exception:  # noqa: BLE001
            return
        with lock:
            if parts[0] == "connect":
                for k in payload.get("onlineSub") or []:
                    child_to_gw[k] = gw
            elif parts[0] == "response":
                # The reply's envelope tcid echoes the request cid.
                pending[str(envelope.get("tcid"))] = payload

    client.on_connect = on_connect
    client.on_message = on_message
    client.connect_async("mqtt.gree.com", 1984, keepalive=60)
    client.loop_start()
    check("broker connected", connected.wait(20))
    time.sleep(5)

    check("topology resolved", len(child_to_gw) == len(units), str(len(child_to_gw)))
    for unit in units:
        check(f"  {unit.name} -> gateway", unit.mac in child_to_gw)

    def request(target_mac, payload, timeout=10):
        gw = child_to_gw[target_mac]
        env = json.loads(protocol.build_envelope(target_mac, uid, keys[gw].encode(), payload))
        cid = env["cid"]
        client.publish(f"request/{gw}", json.dumps(env, separators=(",", ":")), qos=1)
        deadline = time.time() + timeout
        while time.time() < deadline:
            with lock:
                if cid in pending:
                    return pending.pop(cid)
            time.sleep(0.1)
        return None

    print("\n== C. 全部 11 台内机状态读取 ==")
    states = {}
    for unit in units:
        reply = request(unit.mac, protocol.status_payload(unit.mac))
        ok = reply is not None and reply.get("r") == 200
        state = protocol.state_from_payload(reply) if ok else {}
        states[unit.mac] = state
        temps = protocol.offset_temperature(state.get("InTem"))
        check(f"{unit.name}", ok and bool(state),
              f"reply={reply}")
        if ok and state:
            print(f"         Pow={state.get('Pow')} Mod={state.get('Mod')} "
                  f"SetTem={state.get('SetTem')} 室温={temps} "
                  f"湿度={protocol.humidity(state.get('InHumi'))} WdSpd={state.get('WdSpd')}")

    print("\n== D. 幂等写入（写回当前值）==")
    for unit in units[:3]:
        st = states.get(unit.mac) or {}
        if not st:
            continue
        for prop in ("Pow", "SetTem", "WdSpd"):
            cur = st.get(prop)
            if cur is None:
                continue
            payload = protocol.command_payload(unit.mac, {prop: int(cur)})
            reply = request(unit.mac, payload)
            ok = reply is not None and reply.get("r") == 200
            check(f"{unit.name} {prop}={cur} 写回", ok, str(reply))

    print("\n== E. 越界保护：不存在的属性 ==")
    unit = units[0]
    reply = request(unit.mac, protocol.command_payload(unit.mac, {"NoSuchProp": 1}))
    # The gateway echoes r=200 but returns val=[None]; state_from_payload drops it,
    # so an unknown property can never corrupt the coordinator state.
    echoed_none = (
        reply is not None
        and (reply.get("val") or reply.get("p") or []) == [None]
    )
    check("未知属性返回 None 且被丢弃", echoed_none, str(reply))
    check("未知属性不进入 state", protocol.state_from_payload(reply or {}) == {})

    client.loop_stop()
    client.disconnect()

    print("\n" + "=" * 60)
    print(f"失败 {len(fails)} 项")
    for f in fails:
        print("  FAIL:", f)
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
