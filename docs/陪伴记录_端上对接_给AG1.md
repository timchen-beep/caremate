<!-- 作用：给 AG1（端上/陪伴助手）的对接说明——把老人与陪伴助手的对话按天归档到云端，含字段上限、幂等语义、上传时机、Qt 代码骨架与 curl 自验 -->
# 陪伴记录上云：端上对接说明（给 AG1）

这份文档解决一件事：**手机端把「老人和陪伴助手的对话」传到云端，家属在看板能按天翻看。**
云端这边已经做完并验收，端上仓库（`fspro7967/yiban_android_app`，HEAD `27636c7`）目前**一行都没有**——
`src/vm/sync_vm.cpp`、`src/comm/http_client.cpp`、`src/vm/app_core.cpp`、`server/app.py` 里 `grep -i companion` 全是 0。

接口走手机族 `/v1`（与 `/v1/state`、`/v1/events` 同一套令牌、同一个 base），不需要新开账号体系。

---

## 一、端上要写的只有一路

`SyncVM` 现在已经有六路：拉状态、拉计划、上传事件、上传记录、上传计划、呼救。
陪伴记录是**第七路**：把本地攒好的 `{profile, summary, dialogs}` 用 `PUT` 全量覆盖上去。

| 动作 | 方法 | 路径 | 谁可以调 |
| --- | --- | --- | --- |
| 上传（全量覆盖） | `PUT` | `/v1/companion/snapshot` | 老人固定令牌，或配对换来的会话令牌 |
| 读取最新一份 | `GET` | `/v1/companion/snapshot?device_id=<设备>` | 家属令牌（看板用） |
| 读某一天 | `GET` | `/v1/companion/snapshot?device_id=<设备>&day=YYYY-MM-DD` | 家属令牌 |
| 按天翻历史 | `GET` | `/v1/companion/days?device_id=<设备>&limit=7`（默认 60，上限 365） | 家属令牌 |
| 导出一天 | `GET` | `/v1/companion/export?device_id=<设备>&day=YYYY-MM-DD&format=md\|csv` | 家属令牌 |
| 撤回 | `DELETE` | `/v1/companion/snapshot?device_id=<设备>` | 老人令牌（家属要求删除时由看板代发） |

端上只需要实现第一行；其余四个是看板在用。

---

## 二、上传报文

```json
{
  "device_id": "yiban-android-<序列号>",
  "snapshot_at": 1796865000000,
  "profile": {"name": "张阿姨", "age": 78, "likes": "听戏、晒太阳", "mood": "开心"},
  "summary": "今天聊了三次。上午问过降压药吃没吃，中午记了一杯水。",
  "dialogs": [
    {"ts": 1796861400000, "role": "elder", "text": "早上吃了半碗粥，药还没吃。"},
    {"ts": 1796865000000, "role": "agent", "text": "药现在吃吧，吃完我记一下。"}
  ]
}
```

字段规则（超了会怎样，都是实测过的）：

| 字段 | 规则 | 越界行为 |
| --- | --- | --- |
| `device_id` | 1–64 个可见字符，端上生成一次、永久不变 | 缺失 → 400 |
| `snapshot_at` | **毫秒**时间戳。为 0 或不传时，云端按服务器当前时间归档 | 非数字当 0 |
| `profile` | 对象，序列化后 ≤ 16 KB | 413 `too_large` |
| `summary` | 字符串，≤ 4000 字，超了截断 | 截断，不报错 |
| `dialogs` | 数组，≤ 200 条，否则 413 | 413 `too_large`，请只传最近的 |
| `dialogs[].ts` | **毫秒**时间戳；0 表示不知道 | 非数字当 0 |
| `dialogs[].role` | `elder` / `agent`；也接受 `user`/`assistant`/`老人`/`助手`，其余当 `elder` | 归一后入库 |
| `dialogs[].text` | 单句 ≤ 2000 字，超了截断（老人说话不该因为长而丢） | 截断 |
| `dialogs` 总字节 | ≤ 512 KB | 413 `too_large` |

返回：

```json
{"stored_at": "2026-12-10T14:13:17Z", "dialogs": 8, "bytes": 684, "unchanged": false}
```

`unchanged:true` 表示内容和上一次完全一样（云端算 `sha256(profile+summary+dialogs)`），此时 `stored_at` 不变。
端上**不要把 unchanged 当失败重试**。

---

## 三、按天归档是怎么算的

- 归档键是 `(device_id, 本地日期)`，本地日期取自 `snapshot_at` 在服务端时区（`CAREMATE_TZ`，现在是 `Asia/Shanghai`）下的日期。
- 同一天传多次：覆盖当天那一份，取最后一次；**前几天的不会被动**。
- 所以端上只要每天至少传一次，历史就能翻；一天传十次也只留最后一份。
- `snapshot_at` 一定要填毫秒。填 0 会被归到"今天"，跨天补传会把昨天的话记到今天。

---

## 四、什么时候传（建议）

轮询和重传策略按端上已有习惯来，只给三条约束：

1. **防抖 30 秒**：一轮对话结束后攒 30 秒再传，别每句话传一次——每次上传都要序列化全量 `dialogs`。
2. **每天至少一次兜底**：比如 22:00 或老人主动退出陪伴界面时，强制传一次当天全量。
3. **断网补传**：上传失败进本地队列，联网后重发；`unchanged:true` 视为成功；413 说明攒太多，先把 `dialogs` 截到最近 200 条再传。

云端不做的事（别指望）：不生成摘要、不做情绪判断、不存音频。`summary` 和 `profile.mood` 都是端上填什么就存什么，看板只做展示，标签旁写着「仅供参考」。

---

## 五、Qt 代码骨架

`sync_vm.cpp` 里加一个 `uploadCompanion()`，和 `uploadRecords()` 并列：

```cpp
void SyncVM::uploadCompanion()
{
    if (!m_http->isOnline() || m_companionBusy) return;
    const QJsonObject snap = m_core->companionSnapshot();   // profile/summary/dialogs
    if (snap.isEmpty()) return;

    m_companionBusy = true;
    const QString path = QStringLiteral("/companion/snapshot?device_id=%1")
                             .arg(QUrl::toPercentEncoding(m_deviceId));
    m_companionReq = m_http->putJson(path, snap);
}

void SyncVM::onCompanionReplied(quint64 req, int status, const QByteArray &body)
{
    if (req != m_companionReq) return;
    m_companionBusy = false;
    if (status == 200) {
        const QJsonObject o = QJsonDocument::fromJson(body).object();
        m_core->markCompanionUploaded(o.value("stored_at").toString());  // unchanged 也一样
    } else if (status == 413) {
        m_core->trimCompanionDialogs(200);      // 攒太多，截到最近 200 条再试
        m_companionRetrySoon();
    } else if (status == 401) {
        m_core->clearToken();
    } else {
        m_companionRetrySoon();                 // 退避，与事件队列同一套
    }
}
```

`http_client` 目前只有 `getJson` / `postJson`，需要补一个 `putJson(path, QJsonObject)`（照 `postJson` 抄，把 verb 换成 `QNetworkAccessManager::put`）。
如果他们不想动 `http_client`，用已有的 `dispatch(Job)` 传 `PUT` 也等价。

---

## 六、curl 自验（五步，两分钟）

把 `<ELDER_TOKEN>` 换成服务端 `server/.env` 里的 `CAREMATE_ELDER_TOKEN`，`<FAMILY_TOKEN>` 换成家属令牌：

```bash
BASE=http://101.245.109.50:8000

# 1 上传
curl -s -X PUT "$BASE/v1/companion/snapshot" \
  -H "X-Token: <ELDER_TOKEN>" -H "Content-Type: application/json" \
  -d '{"device_id":"check-001","snapshot_at":1796865000000,"profile":{"name":"张阿姨"},"summary":"今天聊了两次。","dialogs":[{"ts":1796861400000,"role":"elder","text":"药吃了吗"},{"ts":1796865000000,"role":"agent","text":"吃过了"}]}'
# → {"stored_at":"…","dialogs":2,"bytes":…,"unchanged":false}

# 2 同样内容再传一次：应当 unchanged=true 且 stored_at 与第一次相同
# 3 家属读最新
curl -s "$BASE/v1/companion/snapshot?device_id=check-001" -H "X-Token: <FAMILY_TOKEN>"

# 4 看历史日期
curl -s "$BASE/v1/companion/days?device_id=check-001&limit=7" -H "X-Token: <FAMILY_TOKEN>"

# 5 导出某天（md 或 csv）
curl -s "$BASE/v1/companion/export?device_id=check-001&day=2026-12-10&format=csv" -H "X-Token: <FAMILY_TOKEN>"

# 撤回，收尾
curl -s -X DELETE "$BASE/v1/companion/snapshot?device_id=check-001" -H "X-Token: <ELDER_TOKEN>"
```

验收口径（云端已逐条测过，`server/test_v1.py` 里的 7 项）：

1. 同一份内容连传两次，第二次 `unchanged:true`、`stored_at` 不变。
2. 家属用 `device_id` 能读到 `profile` / `summary` / 逐句对话。
3. 家属用 `?user_id=` 能列出该老人名下所有设备。
4. 越权读别人的设备 → 403；设备不存在 → 404；不带令牌 → 401。
5. `DELETE` 之后：再读 404，`days` 里也消失。
6. 昨天和今天各传一次 → 两天都能读到，今天覆盖不动昨天。
7. 社区/家属令牌传不了（`PUT`/`DELETE` 只对老人令牌或配对会话开放）→ 403。

---

## 七、上线前别踩的三个坑

- **`device_id` 不要写死成令牌。** 他们仓库 `tools/simulate_device.py` 里 `DEVICE_ID = "7zzbyPW…"` 是我们 11 月那版的老人令牌，照抄会导致换令牌后同一台机器被当成新设备，历史断开。用设备序列号或安装时生成的 UUID。
- **`snapshot_at` 用毫秒，别用秒。** 秒会被当成 1970 年，归档日期全错。
- **列表按条数截断时保留最近的，别保留最早的**：`dialogs[-200:]`，不是 `[:200]`；否则老人最近的对话永远传不上去。

---

## 八、云端已就绪的部分（不用端上管）

- 表 `companion_snapshots`（每设备最新一份）+ `companion_days`（按天归档）。
- 看板「陪伴」页：设备/日期下拉、情绪标签、摘要置顶、按日期分组的对话气泡、导出 Markdown/CSV。
- 保留策略：`python server.py --prune-companion --keep-days 90`，服务端每小时也会自动清一次过期归档。
- 写入权限：`PUT`/`DELETE` 只对老人令牌和配对会话开放；家属与社区令牌一律 403，看板「陪伴」页是只读的（只有设备选择、读取、导出），要撤回得在老人端操作，或运维用老人令牌打一次 `DELETE`。
