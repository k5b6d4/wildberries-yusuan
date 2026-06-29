import json
import os
import shutil
import sqlite3
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from wb_ad_budget_monitor import get_adverts, load_config, load_dotenv


ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DB_PATH = ROOT / "logs" / "monitor.db"
HEARTBEAT_PATH = ROOT / "logs" / "monitor.heartbeat"
SUPERVISOR_LOG = ROOT / "logs" / "monitor_supervisor.log"


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>WB 广告预算监控</title>
  <style>
    :root { color-scheme: light; --border:#d8dee8; --bg:#f6f7f9; --panel:#fff; --text:#172033; --muted:#6b7280; --good:#087f5b; --bad:#c92a2a; --warn:#b7791f; }
    * { box-sizing: border-box; }
    body { margin:0; font:14px/1.45 "Segoe UI", Arial, sans-serif; color:var(--text); background:var(--bg); }
    header { display:flex; align-items:center; justify-content:space-between; padding:14px 18px; background:#172033; color:white; position:sticky; top:0; z-index:2; }
    h1 { font-size:18px; margin:0; font-weight:650; }
    main { padding:16px; max-width:1600px; margin:0 auto; }
    section { background:var(--panel); border:1px solid var(--border); border-radius:6px; margin-bottom:14px; overflow:hidden; }
    h2 { font-size:15px; margin:0; padding:12px 14px; border-bottom:1px solid var(--border); background:#fbfcfe; }
    .grid { display:grid; grid-template-columns:repeat(5, minmax(150px, 1fr)); gap:10px; padding:12px; }
    .metric { border:1px solid var(--border); border-radius:6px; padding:10px; background:#fff; min-height:64px; }
    .metric span { display:block; color:var(--muted); font-size:12px; }
    .metric strong { font-size:18px; }
    .toolbar { display:flex; gap:8px; align-items:center; padding:10px 12px; border-bottom:1px solid var(--border); flex-wrap:wrap; }
    input, select, button { height:32px; border:1px solid var(--border); border-radius:5px; padding:0 9px; background:white; }
    button { cursor:pointer; background:#172033; color:white; border-color:#172033; }
    button.secondary { background:white; color:#172033; }
    button.enable { background:#087f5b; border-color:#087f5b; color:white; }
    button.disable { background:#b7791f; border-color:#b7791f; color:white; }
    button.danger { background:#b42318; border-color:#b42318; }
    table { width:100%; border-collapse:collapse; }
    th, td { border-bottom:1px solid var(--border); padding:7px 8px; text-align:left; vertical-align:top; white-space:nowrap; }
    th { background:#fbfcfe; color:#374151; font-size:12px; position:sticky; top:0; z-index:2; box-shadow:0 1px 0 var(--border); }
    td.wrap { white-space:normal; min-width:220px; max-width:420px; }
    .table-wrap { overflow:auto; max-height:520px; }
    .ok { color:var(--good); font-weight:650; }
    .bad { color:var(--bad); font-weight:650; }
    .warn { color:var(--warn); font-weight:650; }
    .muted { color:var(--muted); }
    .pill { display:inline-block; border:1px solid var(--border); border-radius:999px; padding:2px 7px; font-size:12px; }
    .msg { padding:8px 12px; color:var(--muted); }
    @media (max-width: 900px) { .grid { grid-template-columns:1fr 1fr; } th, td { font-size:12px; } }
  </style>
</head>
<body>
  <header>
    <h1>WB 广告预算监控</h1>
    <div><span id="lastRefresh" class="muted"></span> <button onclick="loadAll()">刷新</button></div>
  </header>
  <main>
    <section>
      <h2>实时状态</h2>
      <div class="grid">
        <div class="metric"><span>心跳状态</span><strong id="heartbeatStatus">-</strong></div>
        <div class="metric"><span>最新心跳</span><strong id="heartbeatTime">-</strong></div>
        <div class="metric"><span>今日充值</span><strong id="todayTopup">-</strong></div>
        <div class="metric"><span>今日操作次数</span><strong id="todayActions">-</strong></div>
        <div class="metric"><span>白名单计划</span><strong id="campaignCount">-</strong></div>
      </div>
    </section>

    <section>
      <h2>白名单与实时数据</h2>
      <div class="toolbar">
        <input id="newCampaignId" placeholder="计划ID">
        <input id="newCampaignName" placeholder="计划名称，可空">
        <label><input id="newAutoStart" type="checkbox" checked style="height:auto"> 预算0暂停后自动启动</label>
        <button onclick="addCampaign()">添加白名单</button>
        <span id="configMessage" class="msg"></span>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr>
            <th>ID</th><th>启用</th><th>名称</th><th>SKU</th><th>状态</th><th>可售/总库存</th><th>预算</th><th>费用</th><th>订单金额</th><th>占比</th><th>判断</th><th>原因</th><th>操作</th>
          </tr></thead>
          <tbody id="campaignRows"></tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>操作历史</h2>
      <div class="table-wrap">
        <table>
          <thead><tr><th>时间</th><th>计划ID</th><th>计划</th><th>动作</th><th>金额</th><th>结果</th><th>信息</th></tr></thead>
          <tbody id="actionRows"></tbody>
        </table>
      </div>
    </section>

    <section>
      <h2>每日历史</h2>
      <div class="toolbar">
        <input id="historyDate" type="date">
        <button onclick="loadHistory()">查询</button>
      </div>
      <div class="table-wrap">
        <table>
          <thead><tr><th>日期</th><th>ID</th><th>计划</th><th>SKU</th><th>可售/总库存</th><th>预算</th><th>费用</th><th>订单金额</th><th>订单</th><th>占比</th><th>判断</th><th>原因</th></tr></thead>
          <tbody id="historyRows"></tbody>
        </table>
      </div>
    </section>
  </main>
<script>
const fmt = v => (v === null || v === undefined || v === '') ? '-' : v;
const cls = (ok) => ok ? 'ok' : 'bad';
const statusText = v => ({'7':'已归档', '9':'进行中', '11':'暂停/启动中'})[String(v)] || fmt(v);
const decisionText = v => ({
  active_budget_low: '进行中，余额低，允许充值',
  active_budget_enough: '进行中，余额充足',
  paused_zero_budget: '暂停且预算为0，允许充值并启动',
  paused_budget_positive: '暂停但预算大于0，不处理',
  paused_auto_start_not_allowed: '暂停自动启动未开启',
  duplicate_sku_lower_spend: '同型号低花费计划，跳过',
  blocked: '已拦截',
  unsupported_status: '状态不支持',
  error: '检查出错'
})[String(v)] || fmt(v);
const reasonText = value => {
  if (!value) return '-';
  const map = {
    stock_below_threshold: '库存低于阈值',
    spend_share_too_high: '付费占比过高',
    no_order_spend_limit: '无订单消耗接近上限',
    budget_unreadable: '预算读取失败',
    recent_topup_cooldown: '刚充值过，冷却中',
    account_daily_topup_limit: '超过账户每日充值上限',
    campaign_daily_topup_limit: '超过单计划每日充值上限',
    campaign_daily_topup_count_limit: '超过单计划每日充值次数',
    budget_not_low: '余额未低于触发线',
    paused_budget_positive: '暂停但仍有预算',
    auto_start_zero_budget_not_allowed: '未允许预算0暂停后自动启动',
    fresh_budget_no_longer_low: '充值前复查余额已恢复',
    fresh_budget_no_longer_zero: '充值前复查预算不再为0',
    fresh_budget_unreadable: '充值前预算读取失败'
  };
  return String(value).split('|').map(part => {
    const [key, rest] = part.split('=', 2);
    if (map[part]) return map[part];
    if (map[key]) return rest ? `${map[key]}：${rest}` : map[key];
    if (key === 'model_key') return `同型号组：${rest || ''}`;
    if (key === 'winner_campaign_id') return `保留计划ID：${rest || ''}`;
    if (key === 'winner_spend') return `保留计划费用：${rest || ''}`;
    if (key === 'own_spend') return `本计划费用：${rest || ''}`;
    if (key && key.startsWith('status_')) return `状态不支持：${key.slice(7)}`;
    return part;
  }).join('；');
};
const actionText = v => ({
  topup: '充值',
  start_request: '启动请求',
  start_verify: '启动复查'
})[String(v)] || fmt(v);
const successText = v => v === 'true' ? '成功' : (v === 'false' ? '失败' : fmt(v));
const stockText = r => `${fmt(r.quantity)} / ${fmt(r.quantity_full)}`;

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const data = await res.json();
  if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
  return data;
}

async function loadStatus() {
  const data = await api('/api/status');
  document.getElementById('heartbeatStatus').textContent = data.heartbeat_ok ? '正常' : '异常';
  document.getElementById('heartbeatStatus').className = cls(data.heartbeat_ok);
  document.getElementById('heartbeatTime').textContent = data.heartbeat || '-';
  document.getElementById('todayTopup').textContent = `${data.today_topup_amount || 0} RUB`;
  document.getElementById('todayActions').textContent = data.today_topup_count || 0;
  document.getElementById('campaignCount').textContent = `${data.enabled_campaigns}/${data.total_campaigns}`;
}

async function loadCampaigns() {
  const data = await api('/api/campaigns');
  const rows = document.getElementById('campaignRows');
  rows.innerHTML = '';
  for (const r of data.rows) {
    const tr = document.createElement('tr');
    const enabled = r.enabled !== false;
    tr.innerHTML = `
      <td>${r.campaign_id}</td>
      <td><span class="${enabled ? 'ok' : 'bad'}">${enabled ? '是' : '否'}</span></td>
      <td class="wrap">${fmt(r.configured_name)}</td>
      <td>${fmt(r.skus)}</td>
      <td>${statusText(r.status)}</td>
      <td>${stockText(r)}</td>
      <td>${fmt(r.budget_total)}</td>
      <td>${fmt(r.spend)}</td>
      <td>${fmt(r.order_sum)}</td>
      <td>${fmt(r.spend_share_pct)}</td>
      <td>${decisionText(r.decision)}</td>
      <td class="wrap">${reasonText(r.blockers)}</td>
      <td>
        <button class="${enabled ? 'disable' : 'enable'}" onclick="toggleCampaign(${r.campaign_id}, ${!enabled})">${enabled ? '停用' : '启用'}</button>
        <button class="danger" onclick="deleteCampaign(${r.campaign_id})">删除</button>
      </td>`;
    rows.appendChild(tr);
  }
}

async function loadActions() {
  const data = await api('/api/actions?limit=100');
  const rows = document.getElementById('actionRows');
  rows.innerHTML = '';
  for (const r of data.rows) {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${fmt(r.checked_at)}</td><td>${r.campaign_id}</td><td class="wrap">${fmt(r.campaign_name)}</td><td>${actionText(r.action)}</td><td>${fmt(r.amount)}</td><td class="${r.success === 'true' ? 'ok' : 'bad'}">${successText(r.success)}</td><td class="wrap">${reasonText(r.message)}</td>`;
    rows.appendChild(tr);
  }
}

async function loadHistory() {
  const date = document.getElementById('historyDate').value;
  const data = await api('/api/history' + (date ? `?date=${date}` : ''));
  const rows = document.getElementById('historyRows');
  rows.innerHTML = '';
  for (const r of data.rows) {
    const tr = document.createElement('tr');
    tr.innerHTML = `<td>${r.date}</td><td>${r.campaign_id}</td><td class="wrap">${fmt(r.configured_name)}</td><td>${fmt(r.skus)}</td><td>${stockText(r)}</td><td>${fmt(r.budget_total)}</td><td>${fmt(r.spend)}</td><td>${fmt(r.order_sum)}</td><td>${fmt(r.orders)}</td><td>${fmt(r.spend_share_pct)}</td><td>${decisionText(r.decision)}</td><td class="wrap">${reasonText(r.blockers)}</td>`;
    rows.appendChild(tr);
  }
}

async function addCampaign() {
  const msg = document.getElementById('configMessage');
  msg.textContent = '保存中...';
  try {
    const body = {
      id: Number(document.getElementById('newCampaignId').value),
      name: document.getElementById('newCampaignName').value,
      auto_start_zero_budget: document.getElementById('newAutoStart').checked
    };
    await api('/api/campaigns/add', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
    msg.textContent = '已保存，下一轮监控自动生效';
    document.getElementById('newCampaignId').value = '';
    document.getElementById('newCampaignName').value = '';
    await loadAll();
  } catch (e) { msg.textContent = e.message; }
}

async function toggleCampaign(id, enabled) {
  await api('/api/campaigns/update', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id, enabled})});
  await loadAll();
}

async function deleteCampaign(id) {
  if (!confirm(`确认删除白名单计划 ${id}？`)) return;
  await api('/api/campaigns/delete', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({id})});
  await loadAll();
}

async function loadAll() {
  await Promise.all([loadStatus(), loadCampaigns(), loadActions(), loadHistory()]);
  document.getElementById('lastRefresh').textContent = new Date().toLocaleTimeString();
}

document.getElementById('historyDate').valueAsDate = new Date();
loadAll();
setInterval(loadAll, 15000);
</script>
</body>
</html>"""


def db_connect() -> sqlite3.Connection:
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def rows_to_dicts(rows: list[sqlite3.Row]) -> list[dict]:
    return [dict(row) for row in rows]


def latest_checks_by_campaign() -> dict[int, dict]:
    if not DB_PATH.exists():
        return {}
    with db_connect() as db:
        rows = db.execute(
            """
            SELECT d.*
            FROM daily_campaign_history d
            JOIN (
                SELECT campaign_id, MAX(checked_at) AS checked_at
                FROM daily_campaign_history
                GROUP BY campaign_id
            ) latest
              ON d.campaign_id = latest.campaign_id
             AND d.checked_at = latest.checked_at
            """
        ).fetchall()
    return {int(row["campaign_id"]): dict(row) for row in rows}


def read_json_body(handler: BaseHTTPRequestHandler) -> dict:
    length = int(handler.headers.get("Content-Length", "0") or "0")
    raw = handler.rfile.read(length).decode("utf-8") if length else "{}"
    return json.loads(raw or "{}")


def save_config(config: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    backup_dir = ROOT / "logs" / "config_backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    if CONFIG_PATH.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        shutil.copy2(CONFIG_PATH, backup_dir / f"config_{stamp}.json")
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, CONFIG_PATH)


def validate_campaign_with_api(campaign_id: int) -> dict:
    load_dotenv(ROOT / ".env")
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise ValueError("WB_API_TOKEN 未配置，无法验证计划ID")
    advert = get_adverts(token, [campaign_id]).get(campaign_id)
    if not advert:
        raise ValueError(f"API 未找到计划 {campaign_id}")
    return advert


def today_string() -> str:
    return datetime.now().strftime("%Y-%m-%d")


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "WBDashboard/1.0"

    def log_message(self, format: str, *args) -> None:
        log_dir = ROOT / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        with (log_dir / "dashboard.log").open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')} {self.address_string()} {format % args}\n")

    def send_json(self, payload: dict, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_html(self) -> None:
        body = HTML.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/":
                self.send_html()
            elif parsed.path == "/api/status":
                self.handle_status()
            elif parsed.path == "/api/campaigns":
                self.handle_campaigns()
            elif parsed.path == "/api/actions":
                self.handle_actions(parsed.query)
            elif parsed.path == "/api/history":
                self.handle_history(parsed.query)
            elif parsed.path == "/api/config":
                self.send_json({"ok": True, "config": load_config(CONFIG_PATH)})
            else:
                self.send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            if parsed.path == "/api/campaigns/add":
                self.handle_add_campaign()
            elif parsed.path == "/api/campaigns/update":
                self.handle_update_campaign()
            elif parsed.path == "/api/campaigns/delete":
                self.handle_delete_campaign()
            else:
                self.send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def handle_status(self) -> None:
        config = load_config(CONFIG_PATH)
        heartbeat = HEARTBEAT_PATH.read_text(encoding="utf-8").strip() if HEARTBEAT_PATH.exists() else ""
        heartbeat_age = None
        if HEARTBEAT_PATH.exists():
            heartbeat_age = int(time.time() - HEARTBEAT_PATH.stat().st_mtime)
        threshold = int(config.get("rules", {}).get("heartbeat_stale_seconds", 600))
        today = today_string()
        amount = 0
        count = 0
        if DB_PATH.exists():
            with db_connect() as db:
                row = db.execute(
                    """
                    SELECT COALESCE(SUM(amount), 0) AS amount, COUNT(*) AS count
                    FROM actions
                    WHERE action_date = ?
                      AND action = 'topup'
                      AND success = 'true'
                      AND dry_run = 'false'
                    """,
                    (today,),
                ).fetchone()
                amount = row["amount"]
                count = row["count"]
        total_campaigns = len(config.get("campaigns", []))
        enabled_campaigns = len([c for c in config.get("campaigns", []) if c.get("enabled", True)])
        self.send_json({
            "ok": True,
            "heartbeat": heartbeat,
            "heartbeat_age_seconds": heartbeat_age,
            "heartbeat_ok": heartbeat_age is not None and heartbeat_age <= threshold,
            "today_topup_amount": amount,
            "today_topup_count": count,
            "total_campaigns": total_campaigns,
            "enabled_campaigns": enabled_campaigns,
        })

    def handle_campaigns(self) -> None:
        config = load_config(CONFIG_PATH)
        latest = latest_checks_by_campaign()
        rows = []
        for campaign in config.get("campaigns", []):
            campaign_id = int(campaign["id"])
            row = latest.get(campaign_id, {})
            merged = {
                "campaign_id": campaign_id,
                "configured_name": campaign.get("name", ""),
                "enabled": campaign.get("enabled", True),
                "auto_start_zero_budget": campaign.get("auto_start_zero_budget", False),
            }
            merged.update(row)
            merged["enabled"] = campaign.get("enabled", True)
            rows.append(merged)
        self.send_json({"ok": True, "rows": rows})

    def handle_actions(self, query: str) -> None:
        params = parse_qs(query)
        limit = min(int(params.get("limit", ["100"])[0]), 500)
        if not DB_PATH.exists():
            self.send_json({"ok": True, "rows": []})
            return
        with db_connect() as db:
            rows = db.execute(
                """
                SELECT checked_at, campaign_id, campaign_name, action, amount, success, message
                FROM actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        self.send_json({"ok": True, "rows": rows_to_dicts(rows)})

    def handle_history(self, query: str) -> None:
        params = parse_qs(query)
        day = params.get("date", [today_string()])[0]
        if not DB_PATH.exists():
            self.send_json({"ok": True, "rows": []})
            return
        with db_connect() as db:
            rows = db.execute(
                """
                SELECT date, campaign_id, configured_name, skus, quantity, quantity_full, budget_total, spend,
                       order_sum, orders, spend_share_pct, decision, blockers
                FROM daily_campaign_history
                WHERE date = ?
                ORDER BY campaign_id DESC
                """,
                (day,),
            ).fetchall()
        self.send_json({"ok": True, "rows": rows_to_dicts(rows)})

    def handle_add_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        if campaign_id <= 0:
            raise ValueError("计划ID必须是数字")

        config = load_config(CONFIG_PATH)
        if any(int(c["id"]) == campaign_id for c in config.get("campaigns", [])):
            raise ValueError("这个计划已经在白名单里")

        advert = validate_campaign_with_api(campaign_id)
        api_name = advert.get("settings", {}).get("name", "")
        name = (body.get("name") or api_name or str(campaign_id)).strip()
        config.setdefault("campaigns", []).append({
            "id": campaign_id,
            "name": name,
            "enabled": True,
            "auto_start_zero_budget": bool(body.get("auto_start_zero_budget", True)),
        })
        save_config(config)
        self.send_json({"ok": True, "campaign": config["campaigns"][-1]})

    def handle_update_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        config = load_config(CONFIG_PATH)
        for campaign in config.get("campaigns", []):
            if int(campaign["id"]) != campaign_id:
                continue
            if "enabled" in body:
                campaign["enabled"] = bool(body["enabled"])
            if "auto_start_zero_budget" in body:
                campaign["auto_start_zero_budget"] = bool(body["auto_start_zero_budget"])
            if "name" in body and str(body["name"]).strip():
                campaign["name"] = str(body["name"]).strip()
            save_config(config)
            self.send_json({"ok": True, "campaign": campaign})
            return
        raise ValueError("计划不在白名单里")

    def handle_delete_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        config = load_config(CONFIG_PATH)
        before = len(config.get("campaigns", []))
        config["campaigns"] = [c for c in config.get("campaigns", []) if int(c["id"]) != campaign_id]
        if len(config["campaigns"]) == before:
            raise ValueError("计划不在白名单里")
        save_config(config)
        self.send_json({"ok": True})


def main() -> None:
    host = "127.0.0.1"
    port = int(os.environ.get("WB_DASHBOARD_PORT", "8787"))
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"WB dashboard listening on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
