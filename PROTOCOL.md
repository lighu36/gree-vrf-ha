# 格力+ 多联机（VRF）云端协议笔记

这些笔记记录了格力**多联机（VRF）**系统在格力+ 云端的通信方式，全部在真实设备上验证过。

参考设备：

| 项目 | 值 |
|---|---|
| App | 格力+（Android `com.gree.greeplus`） |
| 网关（云控） | `MC31-00/F`，三代云控，`mid=60` |
| 网关固件 | `362001066380+U-WB05BRV1.31.bin`，App 显示 V1.31 |
| 协议版本 | `V3.2.M` |
| 内机 `mid` | `6000` / `60a1` / `605e` |
| 区域 | 中国大陆 |

下文所有 MAC、uid、key、token 均为占位符。

---

## 1. 为什么现有集成不工作

### 1.1 局域网路径：完全不可用

在 192.168.3.0/24 全网段实测：

* UDP 7000 单播 / 广播 / `{"t":"scan"}` 全部无响应；254 台并发扫描 0 台响应
* TCP 1–1024 及常见 MQTT/HTTP 端口全扫：**0 个开放**
* 临时放行 Windows 防火墙 UDP 7000 后重扫仍无响应（已排除防火墙）
* 被动监听 7000 端口 10 秒：无主动广播

结论：这批模块**不在局域网暴露任何协议**，只能走云端。

### 1.2 分体机的云端路径：对 VRF 无效

`gree_custom` 的云端 MQTT 路径按**分体机**设计：直接向 `request/<内机MAC>` 发 `{"t":"bind"}`。

实测结果：

* 向 `request/<网关MAC>` 或 `request/<内机MAC>` 发 bind → `TimeoutError`，无任何响应
* 订阅 `#` 全量嗅探，发 bind 后等 20–25 秒 → **收到 0 条消息**
* broker 对 `#`、`status/#` 这类通配符直接返回 SUBACK 失败（ACL 拒绝），所以"嗅探不到"本身是正常的

---

## 2. 真实架构

```
格力+ App / 本集成                    格力云                       云控网关            内机
──────────────────                   ──────                       ────────          ────
HTTPS  ────────────────────────▶  grih.gree.com
       登录 / 家庭 / 设备+key        (REST API)

MQTT/TLS :1984 ────────────────▶  mqtt.gree.com  ◀──────────  MQTT/TLS :1982
        publish  request/<网关MAC>        (同一 broker，       CAN 总线 ──▶ 各台内机
        subscribe response/<网关MAC>/#    不同端口)
                  status/<网关MAC>/<内机MAC>
                  connect/<网关MAC>
```

**关键点：App 从不直接和内机通信。** 它把报文发到**网关的 topic**，在 payload 的 `mac` 字段写目标内机，用**网关的 key** 加密。

---

## 3. 云端 REST API

### 3.1 服务器

| 区域 | REST API | MQTT broker |
|---|---|---|
| 中国大陆 | `https://grih.gree.com` | `mqtt.gree.com` |
| 澳大利亚（含新西兰） | `https://augrih.gree.com` | `mqtt-au.gree.com` |
| 欧洲 | `https://eugrih.gree.com` | `mqtt-eu.gree.com` |
| 北美 | `https://nagrih.gree.com` | `mqtt-na.gree.com` |
| 南美 | `https://sagrih.gree.com` | `mqtt-sa.gree.com` |
| 拉美 | `https://lagrih.gree.com` | `mqtt-la.gree.com` |
| 东亚/东南亚 | `https://hkgrih.gree.com` | `mqtt-as.gree.com` |
| 印度 | `https://ingrih.gree.com` | `mqtt-in.gree.com` |
| 中东 | `https://megrih.gree.com` | `mqtt-me.gree.com` |
| 俄罗斯 | `https://rugrih.gree.com` | `mqtt-ru.gree.com` |

账号只存在于一台服务器上，登错服务器返回 `{"r": 411}`，所以可以逐台试来探测区域。

### 3.2 请求格式

```
POST <base><endpoint>
Content-Type: application/x-www-form-urlencoded
Gaen1: 5ac2bdf935bcca70
Charset: utf-8
```

Body = `base64(AES-128-ECB(PKCS#7(json)))`，key 为 `#G$&^jgfujy6ujxt`。

```jsonc
{
  "api": {
    "appId": "4920681951525131286",
    "r": 1792195200,
    "t": "2026-10-17 00:00:00",
    "vc": "md5(appId_appHash_t_r)"     // appHash = 0fa513124aa97781d1f3f40d61ca1a89
  },
  "datVc": "md5(appHash_<签名字段值用_连接>)",
  ...payload
}
```

响应 `{"enRes": "<base64>"}`，解密后含 `r`（200 成功）。

### 3.3 端点

| 端点 | 参数 | 签名字段 |
|---|---|---|
| `/App/UserLoginV2` | `user`, `psw`, `t` | `user`, `psw`, `t` |
| `/App/GetHomes` | `token`, `uid` | `token`, `uid` |
| `/App/GetDevsInRoomsOfHomeV2` | `token`, `uid`, `homeId` | `token`, `uid`, `homeId` |

`psw = md5(md5(md5(password) + password) + t)`，`t` 是 UTC `"%Y-%m-%d %H:%M:%S"`。

`devs[]` 每项含 `mac`、`name`/`devNoteName`、`key`（16 位 AES 密钥）、`mid`、`ver`、`hid`、`pmac`、`bindTime`。

**`mid == "60"` 是网关**，其余是内机。这是区分两者的唯一可靠依据。

---

## 4. MQTT

| | |
|---|---|
| Host | `mqtt.gree.com`（中国大陆） |
| Port | **1984**，TLS（公共 GlobalSign 证书，正常校验即可） |
| 协议 | MQTT 3.1.1，clean session |
| 用户名 / 密码 | `uid` / `token` |
| Client id | 任意，App 用 `app_<16 hex>` |

Broker 有 per-account ACL，只允许订阅本账号设备的：

| Topic | 方向 | 内容 |
|---|---|---|
| `request/<网关MAC>` | App → 网关 | 指令与状态查询 |
| `response/<网关MAC>/#` | 网关 → App | 应答，`tcid` = 请求的 `cid` |
| `status/<网关MAC>` | 网关 → 所有 | 网关自身信息（retained） |
| `status/<网关MAC>/<内机MAC>` | 网关 → 所有 | **内机完整快照（retained，约 57 个属性）** |
| `connect/<网关MAC>` | broker → 所有 | **retained** 在线通知，`onlineSub` 列出全部内机 |

`#`、`status/#` 这类越界通配符会被 SUBACK 拒绝。

### 4.1 报文信封

```json
{"cid": "4293351429", "i": 0, "pack": "<base64>", "t": "pack", "tcid": "<目标MAC>", "uid": 1234567}
```

`pack` = `base64(AES-128-ECB(PKCS7(json)))`：

* `request/`、`response/`、`status/` 用**网关的 key**
* `connect/` 用格力通用 key `a3K8Bx%2r8Y7#xDh`

实测这批 VRF 设备**不使用** AES-GCM（cipher v2）。

### 4.2 查询与应答

```json
// 发 request/<网关MAC>
{"t": "status", "mac": "<内机MAC>", "cols": ["Pow", "Mod", "SetTem"]}

// 收 response/<网关MAC>/#，通常 < 300ms
{"t": "dat", "mac": "<内机MAC>", "cols": ["Pow", "Mod", "SetTem"], "dat": [0, 4, 24], "r": 200}
```

**一次最多查约 30 个属性。** 实测：4/8/10/12/14/16/18/20/24/30 个都正常返回，传全部 57 个 → 静默丢弃、不回复。

不支持的属性会返回空串或 `null`，需要在解析时丢弃：

```json
{"t": "dat", "cols": ["Pow", "Mod", "SetTem", "TemUn"], "dat": [0, 4, 16, ""], "r": 200}
```

### 4.3 控制

```json
// 发 request/<网关MAC>
{"t": "cmd", "mac": "<内机MAC>", "opt": ["SetTem", "TemUn"], "p": [26, 0]}

// 应答
{"t": "res", "mac": "<内机MAC>", "opt": ["SetTem", "TemUn"], "p": [26, null], "val": [26, null], "r": 200}
```

* 一次可设多个属性
* **不存在的属性不会报错**：返回 `r=200` 但 `val=[null]`，需要按 null 过滤
* 网关**不会**在指令后主动推 `status/`，必须自己轮询
* **`r=200` 不代表生效**：必须再查一次状态回读确认。实测多个属性被静默忽略时同样返回 `r=200`

### 4.3.1 `opt` 顺序敏感（实测）

`opt`/`p` 是**按顺序**应用的，且 `Quiet` 后面跟任何属性会导致**整条命令被丢弃**：

| 载荷 | 结果 |
|---|---|
| `{"Quiet": 1}` | ✅ 生效 |
| `{"Tur": 0, "Quiet": 1}` | ✅ 生效 |
| `{"Quiet": 1, "Tur": 0}` | ❌ 被忽略 |
| `{"Quiet": 1, "WdSpd": 5}` | ❌ 被忽略 |
| `{"Tur": 0, "Quiet": 1, "WdSpd": 5}` | ❌ 被忽略 |

所以要把 `Quiet` 放在 `opt` 的最后一项；同时离开静音/强劲必须显式写 `Quiet=0`、`Tur=0`，否则内机保留旧标志位。

### 4.3.2 回复信封的 `cid` / `tcid` 是互换的

请求里 `cid` = 本端生成的随机号，`tcid` = 目标网关 MAC。**回复里两者交换**：`cid` = 网关 MAC，`tcid` = 请求的 `cid`。

因此匹配请求与应答必须用 `envelope["tcid"]`。按到达顺序配对在并发轮询时会张冠李戴（实测曾因此误读成"设备已关机"）。

### 4.4 在线通知

```json
// connect/<网关MAC>（retained，用通用 key）
{
  "t": "connect", "mac": "<网关MAC>", "online": 1,
  "onlineSub": ["<内机1>", "<内机2>", ...],
  "offlineSub": [], "ts": 1792193413488, "sleep": 0
}
```

`onlineSub` 是**唯一**能拿到"网关 ↔ 内机"归属关系的地方——云端 REST 不提供这个映射。多网关账号必须靠它做拓扑发现。

---

## 5. 属性表

### 5.1 控制 / 状态

| 属性 | 含义 | 取值 |
|---|---|---|
| `Pow` | 开关 | 0 关，1 开 |
| `Mod` | 模式 | 0 自动，1 制冷，2 除湿，3 送风，4 制热 |
| `SetTem` | 目标温度 | ℃ 整数，16–30，**无偏移** |
| `SetDeciTem` | 目标温度 ×10 | 240 = 24.0 ℃ |
| `TemUn` | 温度单位 | 0 ℃，1 ℉ |
| `WdSpd` | 风速 | 0 自动，1 低，2 中低，3 中，4 中高，5 高，6 最大（**≡ `Tur=1`**） |
| `Quiet` | 静音 | 0 关，**只能写 1**（写 2 被静默忽略，与分体机不同） |
| `Tur` | 强劲 | 0 关，1 开，仅制冷/制热；写 1 会强制 `WdSpd=6` |
| `SwUpDn` | 上下扫风 | 本系统内机**只接受 0 关 / 1 全扫**，2–6 被忽略 |
| `SwingLfRig` | 左右扫风 | 本系统内机**无左右导风电机**，任何值都被忽略 |
| `SwhSlp` | 睡眠 | 0/1 |
| `Blo` | 干燥防霉 | 0/1 |
| `Air` | 换气 | 0/1 |
| `SvSt` | 节能 | 0/1 |

### 5.2 传感器

| 属性 | 含义 | 换算 |
|---|---|---|
| `InTem` | 室内（回风）温度 | **+40 偏移**，55 = 15 ℃ |
| `InHumi` | 室内湿度 | %，**≥101 表示未装传感器**（实测 130） |
| `IDURatedCap` | 额定容量 | **0.1 kW**，25 = 2.5 kW（1 匹），140 = 14 kW |
| `TotalEle` | 累计电量 | **0.1 kWh**，见 5.2.1 |
| `ElcEn` | 是否参与电量计量 | 0 不计量（`TotalEle` 恒为 0），1 计量 |
| `UseTime` | 累计运行时长 | h |
| `UseTimeEn` | 是否上报运行时长 | 0/1 |
| `IDUID` / `ODUID` | 内机 / 外机机型码 | 十六进制字符串 |
| `MIdType` | 内机机型 | `6000` / `60a1` / `605e` |

### 5.2.1 `TotalEle` 的单位与归属

**单位是 0.1 kWh，不是 kWh。** 实测两次读取（间隔 2.4 h）：

| | TotalEle | 折算 | 该时段平均功率 |
|---|---|---|---|
| 读数 A | 11630 | 1163.0 kWh | — |
| 读数 B | 11700 | 1170.0 kWh | — |
| 增量 | +70 | **+7.0 kWh** | **2.9 kW** |

当时仅有一台额定 7.1 kW 的内机（李广虎空调）在运行，2.9 kW 的平均功率完全合理。若把原始值当 kWh，增量就是 70 kWh / 2.4 h = 29 kW，超过整机 88.2 kW 之外的任何单机容量，不成立。

**这个计数是外机（ODU）级别的共享值。** 同一网关（即同一外机系统）下的全部内机读到完全相同的数字：

| 网关 | 内机数 | `ElcEn` | `TotalEle` |
|---|---|---|---|
| `...ccc8` | 3 | 0 | 全部 0 |
| `...2139` | 8 | 1 | 全部 11700（读数 A 时全部 11630） |

所以它**不能**当作单台内机的分项电量。要做分项统计，需要额外装分户电表。

### 5.2.2 VRF 不提供室外温湿度

对 148 个候选属性做过全量扫描，**只有 48 个返回有效值**。所有室外类属性均返回空串：

`OutEnvTem`、`OutTem`、`OutHumi`、`EnvTem`、`EnvHumi`、`OutTemEn`、`OutHumiEn`、`OduTem`、`OduHumi`、`AmbTem`、`TemSen`、`TemUn` …

网关自身的 `status/<网关MAC>` 也只有固件信息（`vender`/`mac`/`mid`/`name`/`host`/`hid`/`InHid`/`ver`/`bc`），没有温湿度字段。

`OutEnvTem` 只存在于**分体机**（`mid=10001`）。若格力+ App 里能看到室外温度，那是按手机定位取的天气数据，不是空调传感器。

同理，`InTem` 是**回风温度**（室内机进风口），不是房间中心温度，与 App 显示的室温有 1–2 ℃ 差异属正常。

### 5.3 状态与故障

| 属性 | 含义 |
|---|---|
| `SysSta` | 系统状态 |
| `AllErr` | 是否有故障（0/1） |
| `ErrType1` / `ErrType2` | 故障类型 |
| `IDURunMod` | 内机运行模式 |
| `MasSub` / `MasIDUMod` | 主/从内机标记 |
| `GoOut` | 离家模式 |
| `TemBody` | 体感温度 |

---

## 6. 实测数据（供交叉验证）

11 台内机，全部关机状态，某次快照：

| 内机 | Pow | Mod | SetTem | SetDeciTem | InTem | 实际室温 | InHumi |
|---|---|---|---|---|---|---|---|
| 中央空调1 | 0 | 4 制热 | 16 | 160 | 53 | 13 ℃ | 130（无传感器） |
| 中央空调2 | 0 | 1 制冷 | 26 | 260 | 55 | 15 ℃ | 130 |
| 财务空调 | 0 | 4 制热 | 24 | 240 | 55 | 15 ℃ | 130 |
| 卧室空调 | 0 | 4 制热 | 29 | 290 | 56 | 16 ℃ | 87 |

`+40` 偏移通过多台交叉验证：`InTem=55` 对应室温 15 ℃，`InTem=64` 对应 24 ℃。

---

## 7. 待确认

* `status/<网关>/<内机>` 的 retained 快照何时刷新（观察到它不是每次指令后都更新）
* `{"t":"freqCount", "opt":["SendFreq","FreqTime"]}` 在 VRF 上无响应（分体机有效）
* 是否有可用的主动订阅机制替代轮询
* 网关 `mid=60` 之外是否还有其他网关型号

---

## 8. 免责声明

非官方文档，与格力电器无关联。接口为私有协议，随时可能变更。请勿用于商业用途或安全相关场景。
