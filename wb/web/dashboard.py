import json
import os
import sqlite3
import threading
import time
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from wb.actions.audit_log import ActionRequest, AuditEvent, record_action_request, record_audit_event
from wb.api.auth import ApiAuthError, require_local_api_key
from wb.core.api_request_context import api_request_context
from wb.core.config_schema import ConfigValidationError, validate_config
from wb.core.security import load_dotenv
from wb.services.campaign_service import campaign_name, validate_campaign_exists
from wb.services.config_service import read_config, write_config_atomic
from wb.services.report_service import latest_budget_checks_by_campaign, rows_to_dicts


ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "config.json"
DB_PATH = ROOT / "logs" / "monitor.db"
HEARTBEAT_PATH = ROOT / "logs" / "monitor.heartbeat"
BID_HEARTBEAT_PATH = ROOT / "logs" / "bid_monitor.heartbeat"
SUPERVISOR_LOG = ROOT / "logs" / "monitor_supervisor.log"
BID_SUPERVISOR_LOG = ROOT / "logs" / "bid_monitor_supervisor.log"
CONFIG_WRITE_LOCK = threading.RLock()
MAX_JSON_BODY_BYTES = 64 * 1024
LOCAL_CLIENTS = {"127.0.0.1", "::1", "localhost"}


HTML = r"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>WB 聚合运营台</title>
  <style>
    :root {
      color-scheme: light;
      --bg:#f3f5f8;
      --surface:#ffffff;
      --surface-soft:#f8fafc;
      --line:#d9e0ea;
      --line-strong:#bdc7d5;
      --text:#172033;
      --muted:#667085;
      --accent:#2454a6;
      --accent-soft:#e8eefb;
      --good:#087f5b;
      --good-bg:#e7f6ef;
      --bad:#b42318;
      --bad-bg:#fde8e6;
      --warn:#a15c00;
      --warn-bg:#fff3d7;
    }
    * { box-sizing:border-box; }
    body { margin:0; font:14px/1.45 "Segoe UI", Arial, sans-serif; color:var(--text); background:var(--bg); }
    button, input, select { font:inherit; }
    .app { min-height:100vh; display:grid; grid-template-columns:232px minmax(0, 1fr); }
    .side { background:#111827; color:white; padding:16px 12px; position:sticky; top:0; height:100vh; }
    .brand { padding:4px 8px 16px; border-bottom:1px solid rgba(255,255,255,.16); }
    .brand h1 { font-size:17px; line-height:1.2; margin:0 0 6px; font-weight:700; letter-spacing:0; }
    .brand .sub { color:#b6c0d0; font-size:12px; }
    .nav { display:grid; gap:5px; padding-top:14px; }
    .nav button { height:36px; border:0; border-radius:6px; background:transparent; color:#d9e2ef; text-align:left; padding:0 10px; cursor:pointer; }
    .nav button.active, .nav button:hover { background:#243244; color:white; }
    .content { min-width:0; }
    header { min-height:64px; display:flex; align-items:center; justify-content:space-between; gap:12px; padding:12px 18px; background:var(--surface); border-bottom:1px solid var(--line); position:sticky; top:0; z-index:5; }
    .page-title { display:flex; align-items:center; gap:10px; min-width:0; }
    .page-title h2 { margin:0; font-size:18px; font-weight:700; }
    .topbar { display:flex; align-items:center; justify-content:flex-end; gap:8px; flex-wrap:wrap; }
    main { padding:16px; max-width:1680px; margin:0 auto; }
    .view { display:none; }
    .view.active { display:block; }
    .band { background:var(--surface); border:1px solid var(--line); border-radius:8px; overflow:hidden; margin-bottom:14px; }
    .band-head { min-height:43px; display:flex; align-items:center; justify-content:space-between; gap:12px; padding:10px 12px; border-bottom:1px solid var(--line); background:var(--surface-soft); }
    .band-head h3 { margin:0; font-size:14px; font-weight:700; }
    .band-body { padding:12px; }
    .metrics { display:grid; grid-template-columns:repeat(6, minmax(150px, 1fr)); gap:10px; }
    .metric { background:var(--surface); border:1px solid var(--line); border-radius:8px; padding:10px; min-height:74px; }
    .metric span { display:block; color:var(--muted); font-size:12px; margin-bottom:6px; }
    .metric strong { display:block; font-size:20px; line-height:1.1; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .metric small { display:block; color:var(--muted); margin-top:6px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
    .status-grid { display:grid; grid-template-columns:repeat(3, minmax(240px, 1fr)); gap:10px; }
    .task { border:1px solid var(--line); border-radius:8px; padding:10px; background:var(--surface); min-height:112px; }
    .task-title { display:flex; align-items:center; justify-content:space-between; gap:8px; margin-bottom:8px; }
    .task-title strong { font-size:14px; }
    .task dl { display:grid; grid-template-columns:88px minmax(0, 1fr); margin:0; gap:5px 8px; }
    .task dt { color:var(--muted); }
    .task dd { margin:0; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .toolbar { display:flex; align-items:center; justify-content:space-between; gap:8px; padding:10px 12px; border-bottom:1px solid var(--line); flex-wrap:wrap; }
    .filters { display:flex; gap:8px; align-items:center; flex-wrap:wrap; }
    .history-filters { padding:10px 12px; border-bottom:1px solid var(--line); }
    .date-field { display:flex; align-items:center; gap:6px; color:var(--muted); font-size:12px; white-space:nowrap; }
    .history-summary { color:var(--muted); font-size:12px; }
    .history-totals { display:flex; align-items:stretch; gap:0; overflow:auto; border-bottom:1px solid var(--line); background:var(--surface-soft); }
    .history-total { display:grid; gap:3px; min-width:132px; padding:9px 12px; border-right:1px solid var(--line); }
    .history-total span { color:var(--muted); font-size:12px; white-space:nowrap; }
    .history-total strong { font-size:14px; white-space:nowrap; }
    input, select { height:32px; border:1px solid var(--line-strong); border-radius:6px; background:white; padding:0 9px; min-width:150px; }
    input[type="date"] { min-width:138px; }
    button { height:32px; border:1px solid var(--accent); border-radius:6px; padding:0 10px; background:var(--accent); color:white; cursor:pointer; }
    button.secondary { background:white; color:var(--accent); }
    button.ghost { background:transparent; color:var(--text); border-color:var(--line-strong); }
    .pill { display:inline-flex; align-items:center; max-width:100%; border-radius:999px; padding:2px 8px; border:1px solid var(--line-strong); font-size:12px; color:var(--muted); background:white; white-space:nowrap; }
    .pill.ok { color:var(--good); border-color:#9bd2bd; background:var(--good-bg); }
    .pill.bad { color:var(--bad); border-color:#f2aaa5; background:var(--bad-bg); }
    .pill.warn { color:var(--warn); border-color:#e9c46a; background:var(--warn-bg); }
    .table-wrap { overflow:auto; max-height:560px; }
    table { width:100%; border-collapse:collapse; min-width:960px; }
    th, td { border-bottom:1px solid var(--line); padding:7px 8px; text-align:left; vertical-align:top; white-space:nowrap; }
    th { position:sticky; top:0; z-index:2; background:#f8fafc; color:#384357; font-size:12px; box-shadow:0 1px 0 var(--line); }
    td.wrap { white-space:normal; min-width:220px; max-width:460px; }
    .ok { color:var(--good); font-weight:700; }
    .bad { color:var(--bad); font-weight:700; }
    .warn { color:var(--warn); font-weight:700; }
    .muted { color:var(--muted); }
    .split { display:grid; grid-template-columns:minmax(0, 1.2fr) minmax(360px, .8fr); gap:14px; }
    .config-grid { display:grid; grid-template-columns:repeat(3, minmax(240px, 1fr)); gap:10px; }
    .kv { border:1px solid var(--line); border-radius:8px; padding:10px; background:white; }
    .kv h4 { margin:0 0 8px; font-size:13px; }
    .kv dl { display:grid; grid-template-columns:minmax(120px, .8fr) minmax(0, 1.2fr); gap:6px 10px; margin:0; }
    .kv dt { color:var(--muted); }
    .kv dd { margin:0; min-width:0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
    .status-button { display:inline-flex; align-items:center; justify-content:center; min-width:74px; height:28px; border-radius:6px; border:1px solid var(--line-strong); font-weight:700; font-size:12px; padding:0 8px; }
    .status-button.allow { color:var(--good); border-color:#9bd2bd; background:var(--good-bg); }
    .status-button.block { color:var(--bad); border-color:#f2aaa5; background:var(--bad-bg); }
    .status-button.warn { color:var(--warn); border-color:#e9c46a; background:var(--warn-bg); }
    .status-button.muted { color:var(--muted); background:#f2f4f7; }
    button.status-button { cursor:pointer; }
    button.status-button:disabled { cursor:not-allowed; opacity:.62; }
    .sort-head { display:inline-flex; align-items:center; gap:4px; white-space:nowrap; }
    .sort-controls { display:inline-flex; gap:2px; }
    .sort-btn { width:22px; min-width:22px; height:22px; padding:0; border-radius:5px; font-size:12px; line-height:1; background:white; color:var(--accent); border-color:var(--line-strong); }
    .sort-btn.active { background:var(--accent); border-color:var(--accent); color:white; }
    .clickable-row { cursor:pointer; }
    .clickable-row:hover, .clickable-row.active { background:var(--accent-soft); }
    .mini-button { min-width:54px; height:28px; padding:0 8px; }
    .modal-backdrop { display:none; position:fixed; inset:0; z-index:20; background:rgba(15,23,42,.46); align-items:center; justify-content:center; padding:16px; }
    .modal-backdrop.open { display:flex; }
    .modal { width:min(520px, 100%); background:white; border-radius:8px; border:1px solid var(--line); box-shadow:0 18px 48px rgba(15,23,42,.22); }
    .modal-head { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:12px 14px; border-bottom:1px solid var(--line); }
    .modal-head h3 { margin:0; font-size:15px; }
    .modal-body { display:grid; gap:10px; padding:14px; }
    .modal-body label { display:grid; gap:5px; color:var(--muted); }
    .modal-body input[type="checkbox"] { min-width:auto; height:auto; }
    .modal-actions { display:flex; justify-content:flex-end; gap:8px; padding:12px 14px; border-top:1px solid var(--line); }
    .form-msg { min-height:20px; color:var(--muted); }
    @media (max-width: 1180px) {
      .app { grid-template-columns:1fr; }
      .side { position:relative; height:auto; }
      .nav { grid-template-columns:repeat(3, minmax(0, 1fr)); }
      .metrics { grid-template-columns:repeat(3, minmax(150px, 1fr)); }
      .status-grid, .split, .config-grid { grid-template-columns:1fr; }
    }
    @media (max-width: 760px) {
      header { align-items:flex-start; flex-direction:column; }
      main { padding:10px; }
      .metrics { grid-template-columns:1fr 1fr; }
      .nav { grid-template-columns:1fr 1fr; }
      th, td { font-size:12px; }
    }
  </style>
</head>
<body>
  <div class="app">
    <aside class="side">
      <div class="brand">
        <h1>WB 聚合运营台</h1>
        <div class="sub">本地预览</div>
      </div>
      <nav class="nav" aria-label="页面导航">
        <button class="active" data-view="overview">首页总览</button>
        <button data-view="budget">预算维护</button>
        <button data-view="bids">出价监控</button>
        <button data-view="config">配置状态</button>
      </nav>
    </aside>
    <div class="content">
      <header>
        <div class="page-title">
          <h2 id="pageTitle">首页总览</h2>
          <span id="configMode" class="pill">-</span>
        </div>
        <div class="topbar">
          <span id="budgetChip" class="pill">预算任务 -</span>
          <span id="bidChip" class="pill">出价任务 -</span>
          <span id="tokenChip" class="pill">Token -</span>
          <span id="lastRefresh" class="muted"></span>
          <button class="secondary" onclick="loadAll()">刷新</button>
        </div>
      </header>
      <main>
        <section id="overview" class="view active">
          <div class="band">
            <div class="band-head"><h3>今日总览</h3></div>
            <div class="band-body">
              <div class="metrics">
                <div class="metric"><span>今日自动充值金额</span><strong id="todayTopup">-</strong><small id="todayTopupSub">-</small></div>
                <div class="metric"><span>今日自动充值次数</span><strong id="todayTopupCount">-</strong><small>预算充值</small></div>
                <div class="metric"><span>今日出价提交</span><strong id="todayBidActions">-</strong><small>仅真实提交</small></div>
                <div class="metric"><span>白名单计划</span><strong id="campaignCount">-</strong><small id="campaignSub">-</small></div>
                <div class="metric"><span>最近失败操作</span><strong id="failedCount">-</strong><small>预算 / 出价</small></div>
                <div class="metric"><span>高风险请求</span><strong id="riskCount">-</strong><small>审计记录</small></div>
              </div>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>自动化任务状态</h3></div>
            <div class="band-body">
              <div class="status-grid">
                <div class="task">
                  <div class="task-title"><strong>预算监控</strong><span id="budgetTaskPill" class="pill">-</span></div>
                  <dl><dt>最新心跳</dt><dd id="budgetHeartbeat">-</dd><dt>心跳年龄</dt><dd id="budgetHeartbeatAge">-</dd><dt>阈值</dt><dd id="budgetHeartbeatLimit">-</dd></dl>
                </div>
                <div class="task">
                  <div class="task-title"><strong>出价监控</strong><span id="bidTaskPill" class="pill">-</span></div>
                  <dl><dt>最新心跳</dt><dd id="bidHeartbeat">-</dd><dt>心跳年龄</dt><dd id="bidHeartbeatAge">-</dd><dt>阈值</dt><dd id="bidHeartbeatLimit">-</dd></dl>
                </div>
                <div class="task">
                  <div class="task-title"><strong>运行安全</strong><span id="applyPill" class="pill">-</span></div>
                  <dl><dt>预算模式</dt><dd id="dryRunState">-</dd><dt>全量 apply</dt><dd id="applyAllState">-</dd><dt>Token</dt><dd id="tokenState">-</dd></dl>
                </div>
              </div>
            </div>
          </div>
          <div class="split">
            <div class="band">
              <div class="band-head"><h3>最近失败操作</h3></div>
              <div class="table-wrap">
                <table><thead><tr><th>时间</th><th>来源</th><th>计划ID</th><th>类型</th><th>错误信息</th></tr></thead><tbody id="recentFailureRows"></tbody></table>
              </div>
            </div>
            <div class="band">
              <div class="band-head"><h3>最近高风险 action</h3></div>
              <div class="table-wrap">
                <table><thead><tr><th>时间</th><th>类型</th><th>计划ID</th><th>状态</th></tr></thead><tbody id="riskRows"></tbody></table>
              </div>
            </div>
          </div>
        </section>

        <section id="budget" class="view">
          <div class="band">
            <div class="toolbar">
              <div class="filters">
                <input id="budgetFilter" data-filter-table="campaignRows" placeholder="筛选计划 / SKU / 原因">
              </div>
              <span class="pill warn">配置修改请到配置状态页</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>ID</th><th>启用</th><th>计划名称</th><th>状态</th><th>预算</th><th>今日费用</th><th>订单金额</th><th>付费占比</th><th>库存</th><th>监测启用</th><th>判断</th><th>拦截原因</th></tr></thead>
                <tbody id="campaignRows"></tbody>
              </table>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>预算操作历史</h3></div>
            <div class="table-wrap">
              <table><thead><tr><th>时间</th><th>计划ID</th><th>计划</th><th>动作</th><th>金额</th><th>结果</th><th>信息</th></tr></thead><tbody id="actionRows"></tbody></table>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>每日历史快照</h3><span id="historySummary" class="history-summary">-</span></div>
            <div class="filters history-filters">
              <label class="date-field">查询日期 <input id="historyStartDate" type="date"></label>
              <label class="date-field">结束日期（多日） <input id="historyEndDate" type="date"></label>
              <button type="button" class="secondary" onclick="loadHistory()">查询</button>
              <button type="button" class="ghost" onclick="setHistoryRange(1)">今天</button>
              <button type="button" class="ghost" onclick="setHistoryRange(7)">近 7 天</button>
            </div>
            <div class="history-totals" aria-label="历史查询汇总">
              <div class="history-total"><span>快照数</span><strong id="historySnapshotCount">-</strong></div>
              <div class="history-total"><span>计划数</span><strong id="historyCampaignCount">-</strong></div>
              <div class="history-total"><span>广告费用合计</span><strong id="historySpendTotal">-</strong></div>
              <div class="history-total"><span>订单金额合计</span><strong id="historyOrderTotal">-</strong></div>
              <div class="history-total"><span>订单数合计</span><strong id="historyOrdersTotal">-</strong></div>
              <div class="history-total"><span>付费占比</span><strong id="historySpendShare">-</strong></div>
            </div>
            <div class="table-wrap">
              <table><thead><tr><th>日期</th><th>ID</th><th>计划</th><th>SKU</th><th>库存</th><th>预算</th><th>费用</th><th>订单金额</th><th>订单</th><th>占比</th><th>判断</th><th>原因</th></tr></thead><tbody id="historyRows"></tbody></table>
            </div>
          </div>
        </section>

        <section id="bids" class="view">
          <div class="band">
            <div class="band-head"><h3>广告计划</h3><span id="bidModePill" class="pill">monitor-only</span></div>
            <div class="toolbar">
              <div class="filters">
                <input id="bidCampaignFilter" data-filter-table="bidCampaignRows" placeholder="筛选计划">
              </div>
              <span class="pill warn">点击计划进入详情</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr id="bidCampaignHeaderRow"></tr></thead>
                <tbody id="bidCampaignRows"></tbody>
              </table>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3 id="selectedBidTitle">计划详情</h3></div>
            <div class="toolbar">
              <div class="filters">
                <input id="bidFilter" data-filter-table="bidRows" placeholder="筛选关键词 / 状态">
              </div>
              <span class="pill">只读最新启用关键词状态，不发起改价</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr id="bidHeaderRow"></tr></thead>
                <tbody id="bidRows"></tbody>
              </table>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>出价操作记录</h3></div>
            <div class="toolbar">
              <input id="bidActionFilter" data-filter-table="bidActionRows" placeholder="筛选计划 / 关键词 / API 返回">
              <span class="pill warn">只显示已记录提交，不发起改价</span>
            </div>
            <div class="table-wrap">
              <table>
                <thead><tr><th>时间</th><th>规则</th><th>动作</th><th>计划ID</th><th>计划</th><th>nm_id</th><th>关键词或推荐位</th><th>旧出价</th><th>实际提交出价</th><th>目标档位</th><th>差值</th><th>结果</th><th>API/验证信息</th></tr></thead>
                <tbody id="bidActionRows"></tbody>
              </table>
            </div>
          </div>
        </section>

        <section id="config" class="view">
          <div class="band">
            <div class="band-head"><h3>配置状态</h3><span id="configValidation" class="pill">-</span></div>
            <div class="band-body">
              <div class="config-grid">
                <div class="kv"><h4>预算规则</h4><dl id="budgetRules"></dl></div>
                <div class="kv"><h4>出价规则</h4><dl id="bidRules"></dl></div>
                <div class="kv"><h4>安全开关</h4><dl id="safetyRules"></dl></div>
              </div>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>白名单计划</h3><button class="secondary" onclick="openAddCampaignModal()">添加计划</button></div>
            <div class="table-wrap">
              <table><thead><tr><th>计划ID</th><th>名称</th><th>启用</th><th>预算0自动启动</th></tr></thead><tbody id="configCampaignRows"></tbody></table>
            </div>
          </div>
          <div class="band">
            <div class="band-head"><h3>配置修改审计</h3></div>
            <div class="table-wrap">
              <table><thead><tr><th>时间</th><th>action</th><th>状态</th><th>审批</th><th>请求值</th></tr></thead><tbody id="configAuditRows"></tbody></table>
            </div>
          </div>
        </section>
      </main>
    </div>
  </div>
  <div id="addCampaignModal" class="modal-backdrop" role="dialog" aria-modal="true" aria-labelledby="addCampaignTitle">
    <div class="modal">
      <div class="modal-head">
        <h3 id="addCampaignTitle">添加白名单计划</h3>
        <button class="ghost mini-button" onclick="closeAddCampaignModal()">关闭</button>
      </div>
      <div class="modal-body">
        <label>计划 ID
          <input id="newCampaignId" inputmode="numeric" placeholder="例如 37073953">
        </label>
        <label>计划名称
          <input id="newCampaignName" placeholder="可空，保存时优先使用 WB API 名称">
        </label>
        <label>
          <span><input id="newAutoStart" type="checkbox" checked> 预算为 0 且暂停时允许自动启动</span>
        </label>
        <div id="configMessage" class="form-msg"></div>
      </div>
      <div class="modal-actions">
        <button class="secondary" onclick="closeAddCampaignModal()">取消</button>
        <button onclick="addCampaign()">添加</button>
      </div>
    </div>
  </div>
<script>
const state = {
  today: null,
  campaigns: [],
  bids: [],
  bidActions: [],
  audit: [],
  bidActionIndexes: { submitted: new Map(), disabled: new Map() },
  selectedBidCampaignId: null,
  bidSort: { key: 'keyword', dir: 'asc' }
};
const bidColumns = [
  {key:'keyword', label:'关键词'},
  {key:'current_bid', label:'当前出价'},
  {key:'grade', label:'等级'},
  {key:'current_r_band', label:'当前R价位区间'},
  {key:'historical_bid', label:'历史出价'},
  {key:'submitted_bid', label:'最近提交出价'},
  {key:'effect_status', label:'出价后状态'},
  {key:'effect_score', label:'状态评分'},
  {key:'last_check', label:'最新检查'},
  {key:'last_action', label:'最近操作'},
  {key:'mode', label:'模式'}
];
const fmt = v => (v === null || v === undefined || v === '') ? '-' : v;
const esc = v => String(fmt(v)).replace(/[&<>"']/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const cls = ok => ok ? 'ok' : 'bad';
const pillCls = ok => ok ? 'pill ok' : 'pill bad';
const secondsText = v => v === null || v === undefined ? '-' : `${v}s`;
const rub = v => (v === null || v === undefined || v === '') ? '-' : `${Number(v || 0).toLocaleString('ru-RU')} RUB`;
const stockText = r => `${fmt(r.quantity)} / ${fmt(r.quantity_full)}`;
const statusText = v => ({'7':'已归档','9':'进行中','11':'暂停/启动中'})[String(v)] || fmt(v);
const actionText = v => ({
  topup:'充值', start_request:'启动请求', start_verify:'启动复查',
  set_keyword_bid:'关键词改价', set_recommendation_bid:'推荐位改价',
  disable_keyword:'禁用关键词', campaign_whitelist_add:'添加白名单计划',
  campaign_whitelist_update:'更新白名单计划', campaign_whitelist_delete:'删除白名单计划'
})[String(v)] || fmt(v);
const sourceText = v => ({budget:'预算监控', bid:'出价监控', system:'系统事件', legacy_budget:'历史预算操作', legacy_bid:'历史出价操作', web:'网页控制台'})[String(v)] || fmt(v);
const failureActionText = v => ({
  topup:'充值失败', start_request:'启动请求失败', start_verify:'启动复查失败',
  warning:'警告', error:'错误', set_keyword_bid:'关键词改价失败',
  set_recommendation_bid:'推荐位改价失败', disable_keyword:'禁用关键词失败'
})[String(v)] || actionText(v);
const successText = v => v === 'true' ? '成功' : (v === 'false' ? '失败' : fmt(v));
const statusValueText = v => ({true:'成功', false:'失败', queued:'已排队', requested:'已请求', applied:'已应用', blocked:'已阻止', pending:'待审批', not_required:'无需审批'})[String(v)] || fmt(v);
const decisionText = v => ({
  active_budget_low:'允许充值', active_budget_enough:'余额充足', paused_zero_budget:'允许充值并启动',
  paused_budget_positive:'暂停但有预算', paused_positive_after_zero_topup:'充值后待启动',
  paused_auto_start_not_allowed:'未允许启动',
  duplicate_sku_lower_spend:'同型号跳过', blocked:'已拦截', unsupported_status:'状态不支持',
  error:'检查出错', change:'建议变更', hold:'保持', increase:'建议上调', decrease:'建议下调',
  disable:'建议禁用'
})[String(v)] || fmt(v);
const parseJsonValue = value => {
  if (!value) return {};
  if (typeof value === 'object') return value;
  try {
    const parsed = JSON.parse(String(value));
    return parsed && typeof parsed === 'object' ? parsed : {};
  } catch (e) {
    return {};
  }
};
const statsFor = row => parseJsonValue(row.stats_json);
const bidEffectFor = row => parseJsonValue(statsFor(row).bid_effect);
const targetBandFor = row => statsFor(row).target_band || '-';
const messageObject = value => parseJsonValue(value);
const targetBandFromMessage = value => messageObject(value).target_band || '-';
const hasNumericValue = value => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
const bidValueText = value => hasNumericValue(value) ? String(Number(value)) : '-';
function currentRBandRank(row) {
  if (![row.current_bid, row.r50, row.r61, row.r76].every(hasNumericValue)) return '';
  const bid = Number(row.current_bid);
  const r50 = Number(row.r50);
  const r61 = Number(row.r61);
  const r76 = Number(row.r76);
  if (bid <= r50) return 0;
  if (bid <= r61) return 1;
  if (bid <= r76) return 2;
  return 3;
}
function currentRBandFor(row) {
  const rank = currentRBandRank(row);
  if (rank === '') return '-';
  const r50 = bidValueText(row.r50);
  const r61 = bidValueText(row.r61);
  const r76 = bidValueText(row.r76);
  if (rank === 0) return `≤R50 (≤${r50})`;
  if (rank === 1) return `R50-R61 (${r50}-${r61})`;
  if (rank === 2) return `R61-R76 (${r61}-${r76})`;
  return `>R76 (${r76}+)`;
}
const effectStatusText = value => ({
  disabled:'效果评分关闭', no_action_history:'无历史改价', missing_action_time:'缺少改价时间',
  missing_action_snapshot:'缺少改价时快照', observing:'观察中', pending_window:'观察窗口未到',
  low_sample:'样本不足', invalid_sample:'无效样本', inconclusive_hold:'无法判断，保持当前价',
  provisional_positive:'暂时正向，继续观察', window_mismatch:'统计窗口不一致',
  counter_regression:'累计指标回退', funnel_inconsistent:'漏斗指标矛盾',
  downshift:'建议降档', waste_watch:'消耗观察', disable_watch:'禁用观察',
  effective:'效果良好', neutral:'效果中性', lockout:'降档锁定中'
})[String(value)] || fmt(value);
const effectStatusClass = status => {
  if (['downshift', 'waste_watch', 'disable_watch', 'lockout'].includes(String(status))) return 'warn';
  if (String(status) === 'effective') return 'allow';
  if (!status || ['no_action_history', 'pending_window', 'low_sample', 'observing', 'neutral', 'disabled'].includes(String(status))) return 'muted';
  return 'block';
};
const effectStatusBadge = effect => {
  const status = effect && effect.status;
  return `<span class="status-button ${effectStatusClass(status)}">${esc(effectStatusText(status))}</span>`;
};
const isDisableCandidate = row => row.decision === 'disable' || String(row.reason || '').includes('auto_disable_candidate');
const hasEffectAlert = row => {
  const effect = bidEffectFor(row);
  return ['downshift', 'waste_watch', 'disable_watch', 'lockout'].includes(String(effect.status)) ||
    String(row.reason || '').includes('effect_downshift') ||
    String(row.reason || '').includes('effect_lockout') ||
    String(row.reason || '').includes('effect_D_R50_waste_watch') ||
    String(row.reason || '').includes('effect_E_disable_watch');
};
const reasonText = value => {
  if (!value) return '-';
  const map = {
    stock_below_threshold:'库存低于阈值', spend_share_too_high:'付费占比过高',
    no_order_spend_limit:'无订单消耗接近上限', budget_unreadable:'预算读取失败',
    budget_negative:'预算接口返回负数', recent_topup_cooldown:'充值冷却中',
    account_daily_topup_limit:'账户每日上限', campaign_daily_topup_limit:'单计划每日金额上限',
    campaign_daily_topup_count_limit:'单计划每日次数上限', campaign_20m_topup_count_limit:'20分钟内已充值',
    campaign_1h_topup_count_limit:'1小时内次数上限', budget_not_low:'余额未低于触发线',
    paused_budget_positive:'暂停但仍有预算', pending_zero_topup_start:'程序充值后等待启动',
    auto_start_zero_budget_not_allowed:'未允许预算0自动启动', low_volume:'数据量不足',
    already_near_target:'接近目标价', daily_change_limit:'每日次数上限', cooldown:'冷却中',
    min_bid_floor:'最低出价保护', monitor_only:'只监控', direct_recommendation:'使用关键词推荐价',
    missing_target:'缺少目标出价', early_adjustment:'大幅变化，允许提前调整',
    auto_disable_candidate:'自动禁用候选', disable:'建议禁用', disabled:'规则关闭',
    pending_window:'效果观察窗口未到', low_sample:'改价后样本不足',
    no_action_history:'无历史改价', missing_action_snapshot:'缺少改价时快照',
    missing_action_time:'缺少改价时间', observing:'效果观察中',
    effect_lockout_after_downshift:'降档后锁定中',
    effect_downshift_A_R76_to_R61:'A 词 R76 效果差，降到 R61',
    effect_downshift_B_R76_to_R61:'B 词 R76 效果差，降到 R61',
    effect_downshift_C_R61_to_R50:'C 词 R61 效果差，降到 R50',
    effect_D_R50_waste_watch:'D 词 R50 消耗观察',
    effect_E_disable_watch:'E 词禁用观察',
    effect_positive:'改价后效果良好',
    effect_neutral:'改价后效果中性',
    effect_one_order_provisional_positive:'已有1单但证据不足，继续观察',
    effect_low_sample_wait_to_48h:'样本不足，最长观察到48小时',
    effect_low_sample_48h_inconclusive_hold:'48小时仍样本不足，保持当前价',
    effect_window_mismatch:'统计窗口不一致，禁止写价',
    effect_counter_regression:'累计指标回退，禁止写价',
    effect_funnel_inconsistent:'漏斗指标矛盾，禁止写价',
    daypart_low_traffic_no_increase:'低流量时段禁止自动加价',
    keyword_daily_normal_change_limit:'普通写价每日次数已满',
    keyword_daily_safety_change_limit:'安全动作每日次数已满',
    keyword_daily_hard_write_limit:'关键词每日写入硬上限已满',
    recommendation_observation_extended_to_48h:'推荐位观察延长到48小时',
    recommendation_observation_extended_to_72h:'推荐位观察延长到72小时',
    recommendation_observation_max_duration_inconclusive:'推荐位72小时仍无法判断，保持当前价',
    recommendation_observation_inconclusive_retest_cooldown:'推荐位无法判断后的重测冷却中'
  };
  return String(value).split('|').map(part => {
    const [key, rest] = part.split('=', 2);
    if (map[part]) return map[part];
    if (map[key]) return rest ? `${map[key]}：${rest}` : map[key];
    if (key === 'model_key') return `同型号组：${rest || ''}`;
    if (key === 'winner_campaign_id') return `保留计划ID：${rest || ''}`;
    if (key === 'own_spend') return `本计划费用：${rest || ''}`;
    if (part.startsWith('low_volume_') && part.endsWith('_views')) return `数据量不足：${part.replace('low_volume_', '').replace('_views', '')} 浏览`;
    if (part.startsWith('effect_missing_') && part.endsWith('_target')) return `效果降档缺少 ${part.replace('effect_missing_', '').replace('_target', '')} 目标价`;
    if (part.startsWith('effect_')) return `效果规则：${part}`;
    return part;
  }).join('；');
};
const messageText = value => {
  if (!value) return '-';
  const text = String(value);
  const direct = {
    fresh_budget_unreadable:'充值前预算读取失败',
    fresh_budget_negative:'充值前预算为负数，已跳过',
    fresh_budget_no_longer_low:'充值前复查余额已恢复',
    fresh_budget_no_longer_zero:'充值前复查预算不再为 0',
    dry_run:'dry-run 模拟记录',
    started:'启动请求已提交'
  };
  if (direct[text]) return direct[text];
  if (text.includes('advert has no budget to start')) return '广告计划没有可启动预算';
  if (text.includes('API error')) return text.replace('API error', '接口错误');
  if (text.includes('check_once_failed')) {
    if (text.includes('The handshake operation timed out')) return '单轮检查失败：接口 SSL 握手超时';
    if (text.includes('UNEXPECTED_EOF_WHILE_READING')) return '单轮检查失败：SSL 连接提前关闭';
    let translated = text.replace('check_once_failed:', '单轮检查失败：');
    translated = translated.replace('<timed out>', '执行超时');
    translated = translated.replace('timed out', '执行超时');
    translated = translated.replace('<EOF occurred in violation of protocol', '连接提前关闭');
    translated = translated.replace('EOF occurred in violation of protocol', '连接提前关闭');
    translated = translated.replace(/<urlopen error /g, '');
    translated = translated.replace(/>/g, '');
    return translated;
  }
  if (text.includes('<timed out>')) return text.replace('<timed out>', '执行超时');
  if (text.includes('timed out')) return text.replace('timed out', '执行超时');
  if (text.includes('EOF occurred in violation of protocol')) return text.replace('EOF occurred in violation of protocol', '连接提前关闭');
  if (text.trim().startsWith('{')) {
    try {
      const parsed = JSON.parse(text);
      const parts = [];
      if ('error' in parsed) parts.push(`错误：${parsed.error}`);
      if ('reason' in parsed) parts.push(`原因：${reasonText(parsed.reason)}`);
      if ('before_budget_total' in parsed) parts.push(`充值前预算：${parsed.before_budget_total}`);
      if ('after_budget_total' in parsed) parts.push(`充值后预算：${parsed.after_budget_total}`);
      if ('status' in parsed) parts.push(`状态：${statusText(parsed.status)}`);
      if ('budget_total' in parsed) parts.push(`预算：${parsed.budget_total}`);
      if ('actual_bid' in parsed) parts.push(`验证出价：${parsed.actual_bid}`);
      if ('verified_bid' in parsed) parts.push(`验证出价：${parsed.verified_bid ?? '-'}`);
      if ('verified_state' in parsed) {
        const state = parseJsonValue(parsed.verified_state);
        if ('in_minus' in state) parts.push(`禁用验证：${state.in_minus ? '已进 minus' : '未确认'}`);
        else parts.push('禁用验证：已返回');
      }
      if ('score' in parsed) parts.push(`评分：${parsed.score}`);
      if ('grade' in parsed) parts.push(`等级：${parsed.grade}`);
      if ('target_band' in parsed) parts.push(`目标档位：${parsed.target_band || '-'}`);
      if ('bid_effect' in parsed) {
        const effect = parseJsonValue(parsed.bid_effect);
        if (effect.status) parts.push(`效果：${effectStatusText(effect.status)}`);
        if ('score' in effect) parts.push(`效果分：${effect.score}`);
        if (effect.reason) parts.push(`效果原因：${reasonText(effect.reason)}`);
      }
      if ('api_response' in parsed) {
        const apiResponse = parsed.api_response;
        if (apiResponse === 'success') parts.push('接口返回：成功');
        else if (apiResponse && typeof apiResponse === 'object' && apiResponse.error) parts.push(`接口错误：${apiResponse.error}`);
        else parts.push('接口已返回');
      }
      return parts.length ? parts.join('；') : text;
    } catch (e) {
      return reasonText(text);
    }
  }
  return reasonText(text);
};

async function api(path) {
  const res = await fetch(path);
  const data = await res.json();
  if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
  return data;
}

async function postApi(path, payload) {
  const dashboardKey = window.localStorage.getItem('WB_DASHBOARD_API_KEY') || '';
  const headers = {'Content-Type': 'application/json'};
  if (dashboardKey) headers['X-WB-Dashboard-Key'] = dashboardKey;
  const res = await fetch(path, {
    method: 'POST',
    headers,
    body: JSON.stringify(payload)
  });
  const data = await res.json();
  if (!res.ok || data.ok === false) throw new Error(data.error || res.statusText);
  return data;
}

function setText(id, value) {
  const node = document.getElementById(id);
  if (node) node.textContent = fmt(value);
}

function setPill(id, text, ok, warn = false) {
  const node = document.getElementById(id);
  if (!node) return;
  node.textContent = text;
  node.className = warn ? 'pill warn' : pillCls(ok);
}

function rowHtml(cells) {
  return `<tr>${cells.map(cell => `<td class="${cell.wrap ? 'wrap' : ''}">${cell.html ? cell.value : esc(cell.value)}</td>`).join('')}</tr>`;
}

function renderEmpty(tbodyId, colspan, text = '暂无记录') {
  document.getElementById(tbodyId).innerHTML = `<tr><td class="muted" colspan="${colspan}">${esc(text)}</td></tr>`;
}

function bidCampaignColumns() {
  return ['计划ID', '计划', '当前计划启用状态', '最新检查', '搜索改价次数（当日）', '推荐位改价次数（当日）', '禁用次数（7天）', '监测启用'];
}

function renderBidCampaignHeader() {
  const node = document.getElementById('bidCampaignHeaderRow');
  if (!node) return;
  node.innerHTML = bidCampaignColumns().map(label => `<th>${esc(label)}</th>`).join('');
}

function renderBidHeader() {
  const node = document.getElementById('bidHeaderRow');
  if (!node) return;
  node.innerHTML = bidColumns.map(col => {
    const ascActive = state.bidSort.key === col.key && state.bidSort.dir === 'asc';
    const descActive = state.bidSort.key === col.key && state.bidSort.dir === 'desc';
    return `<th><span class="sort-head"><span>${esc(col.label)}</span><span class="sort-controls">
      <button class="sort-btn ${ascActive ? 'active' : ''}" title="${esc(col.label)}升序" onclick="setBidSort('${esc(col.key)}','asc')">↑</button>
      <button class="sort-btn ${descActive ? 'active' : ''}" title="${esc(col.label)}降序" onclick="setBidSort('${esc(col.key)}','desc')">↓</button>
    </span></span></th>`;
  }).join('');
}

function setBidSort(key, dir) {
  state.bidSort = { key, dir };
  renderBidHeader();
  renderBids();
}

function bidSortValue(row, key) {
  let value;
  if (key === 'keyword') value = row.norm_query;
  else if (key === 'grade') value = row.grade;
  else if (key === 'current_r_band') value = currentRBandRank(row);
  else if (key === 'historical_bid') value = historicalBidFor(row);
  else if (key === 'submitted_bid') value = submittedBidFor(row);
  else if (key === 'effect_status') value = keywordEffectFor(row).status;
  else if (key === 'effect_score') value = keywordEffectFor(row).score;
  else if (key === 'last_check') value = row.checked_at;
  else if (key === 'last_action') value = actionTimeFor(row);
  else if (key === 'mode') value = row.dry_run === 'true' ? 'monitor-only' : 'apply';
  else value = row[key];
  if (value === null || value === undefined || value === '') return '';
  const numericKeys = new Set(['current_bid', 'current_r_band', 'historical_bid', 'submitted_bid', 'effect_score']);
  if (numericKeys.has(key)) return Number(value) || 0;
  return String(value).toLowerCase();
}

function sortedBidRows(rows) {
  const { key, dir } = state.bidSort;
  const sign = dir === 'asc' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const av = bidSortValue(a, key);
    const bv = bidSortValue(b, key);
    if (typeof av === 'number' && typeof bv === 'number') return (av - bv) * sign;
    return String(av).localeCompare(String(bv), 'zh-Hans-CN', {numeric:true}) * sign;
  });
}

function filterTable(tableId, query) {
  const q = String(query || '').trim().toLowerCase();
  document.querySelectorAll(`#${tableId} tr`).forEach(row => {
    row.style.display = !q || row.textContent.toLowerCase().includes(q) ? '' : 'none';
  });
}

async function loadStatus() {
  const data = await api('/api/status');
  state.today = data.today || state.today;
  setText('todayTopup', rub(data.today_topup_amount));
  setText('todayTopupSub', `${data.today_topup_count || 0} 次`);
  setText('todayTopupCount', data.today_topup_count || 0);
  setText('todayBidActions', data.today_bid_action_count || 0);
  setText('campaignCount', `${data.enabled_campaigns}/${data.total_campaigns}`);
  setText('campaignSub', '启用 / 全部');
  setText('failedCount', data.recent_failures.length);
  setText('riskCount', data.high_risk_actions.length);
  setPill('budgetChip', `预算任务 ${data.budget_heartbeat.ok ? '正常' : '异常'}`, data.budget_heartbeat.ok);
  setPill('bidChip', `出价任务 ${data.bid_heartbeat.ok ? '正常' : '异常'}`, data.bid_heartbeat.ok);
  setPill('budgetTaskPill', data.budget_heartbeat.ok ? '正常' : '异常', data.budget_heartbeat.ok);
  setPill('bidTaskPill', data.bid_heartbeat.ok ? '正常' : '异常', data.bid_heartbeat.ok);
  setPill('tokenChip', data.token_configured ? 'Token 已配置' : 'Token 未配置', data.token_configured);
  setPill('configMode', data.dry_run ? '预算 dry-run' : '预算 live', data.dry_run, !data.dry_run);
  setPill('applyPill', data.allow_apply_all_campaigns ? '允许全量 apply' : '禁止全量 apply', !data.allow_apply_all_campaigns, data.allow_apply_all_campaigns);
  setPill('bidModePill', data.allow_apply_all_campaigns ? 'apply all 已允许' : 'monitor-only 默认', !data.allow_apply_all_campaigns, data.allow_apply_all_campaigns);
  setText('budgetHeartbeat', data.budget_heartbeat.value);
  setText('budgetHeartbeatAge', secondsText(data.budget_heartbeat.age_seconds));
  setText('budgetHeartbeatLimit', secondsText(data.budget_heartbeat.threshold_seconds));
  setText('bidHeartbeat', data.bid_heartbeat.value);
  setText('bidHeartbeatAge', secondsText(data.bid_heartbeat.age_seconds));
  setText('bidHeartbeatLimit', secondsText(data.bid_heartbeat.threshold_seconds));
  setText('dryRunState', data.dry_run ? 'dry_run=true' : 'dry_run=false');
  setText('applyAllState', String(data.allow_apply_all_campaigns));
  setText('tokenState', data.token_source || '-');
  renderFailures(data.recent_failures);
  renderRisks(data.high_risk_actions);
  if (state.bids.length) renderBidCampaigns();
}

function todayKey() {
  return state.today || new Date().toLocaleDateString('en-CA');
}

function actionDateKey(action) {
  return action.action_date || String(action.checked_at || '').slice(0, 10);
}

function isTodayAction(action) {
  return actionDateKey(action) === todayKey();
}

function isRecentAction(action, days) {
  const actionDate = actionDateKey(action);
  if (!actionDate) return false;
  const todayTime = Date.parse(`${todayKey()}T00:00:00`);
  const actionTime = Date.parse(`${actionDate}T00:00:00`);
  if (!Number.isFinite(todayTime) || !Number.isFinite(actionTime)) return false;
  const diffDays = Math.floor((todayTime - actionTime) / 86400000);
  return diffDays >= 0 && diffDays < days;
}

function renderFailures(rows) {
  if (!rows.length) return renderEmpty('recentFailureRows', 5);
  document.getElementById('recentFailureRows').innerHTML = rows.map(r => rowHtml([
    {value:r.checked_at}, {value:sourceText(r.source)}, {value:r.campaign_id}, {value:failureActionText(r.action)}, {value:messageText(r.message), wrap:true}
  ])).join('');
}

function renderRisks(rows) {
  if (!rows.length) return renderEmpty('riskRows', 4);
  document.getElementById('riskRows').innerHTML = rows.map(r => rowHtml([
    {value:r.created_at || r.checked_at}, {value:actionText(r.action_type || r.action)}, {value:r.campaign_id}, {value:statusValueText(r.status || r.success)}
  ])).join('');
}

async function loadCampaigns() {
  const data = await api('/api/campaigns');
  const rows = data.rows || [];
  state.campaigns = rows;
  if (!rows.length) return renderEmpty('campaignRows', 12);
  document.getElementById('campaignRows').innerHTML = rows.map(r => {
    const enabled = r.enabled !== false;
    const startLabel = enabled ? '启用' : '禁用';
    const startTitle = enabled ? '点击停用这个监测计划' : '点击启用这个监测计划';
    const startBadge = `<button type="button" class="status-button ${enabled ? 'allow' : 'block'}" title="${esc(startTitle)}" onclick="toggleCampaignEnabled(${Number(r.campaign_id)}, ${enabled})">${esc(startLabel)}</button>`;
    return rowHtml([
      {value:r.campaign_id}, {value:enabled ? '是' : '否', html:true},
      {value:r.configured_name, wrap:true}, {value:statusText(r.status)}, {value:r.budget_total},
      {value:r.spend}, {value:r.order_sum}, {value:r.spend_share_pct}, {value:stockText(r)},
      {value:startBadge, html:true}, {value:decisionText(r.decision)}, {value:reasonText(r.blockers), wrap:true}
    ]).replace(enabled ? '<td>是</td>' : '<td>否</td>', enabled ? '<td><span class="ok">是</span></td>' : '<td><span class="bad">否</span></td>');
  }).join('');
  filterTable('campaignRows', document.getElementById('budgetFilter').value);
  if (state.bids.length) renderBidCampaigns();
}

async function toggleCampaignEnabled(campaignId, enabled) {
  await postApi('/api/campaigns/update', {id: campaignId, enabled: !enabled});
  await Promise.all([loadStatus(), loadCampaigns(), loadConfigSummary(), loadAudit()]);
}

async function loadActions() {
  const data = await api('/api/actions?limit=120');
  if (!data.rows.length) return renderEmpty('actionRows', 7);
  document.getElementById('actionRows').innerHTML = data.rows.map(r => rowHtml([
    {value:r.checked_at}, {value:r.campaign_id}, {value:r.campaign_name, wrap:true}, {value:actionText(r.action)},
    {value:r.amount}, {value:successText(r.success)}, {value:messageText(r.message), wrap:true}
  ])).join('');
}

async function loadHistory() {
  const start = document.getElementById('historyStartDate').value;
  const end = document.getElementById('historyEndDate').value;
  if (!start) {
    renderHistoryTotals([]);
    setText('historySummary', '请选择查询日期');
    return renderEmpty('historyRows', 12, '请选择查询日期');
  }
  const queryEnd = end || start;
  if (start > queryEnd) {
    renderHistoryTotals([]);
    setText('historySummary', '结束日期不能早于开始日期');
    return renderEmpty('historyRows', 12, '结束日期不能早于开始日期');
  }
  setText('historySummary', '正在查询...');
  try {
    const params = end ? new URLSearchParams({start, end: queryEnd}) : new URLSearchParams({date:start});
    const data = await api(`/api/history?${params.toString()}`);
    const rows = data.rows || [];
    renderHistoryTotals(rows);
    setText('historySummary', start === queryEnd ? `${start} 当天 · ${rows.length} 条` : `${start} 至 ${queryEnd} · ${rows.length} 条`);
    if (!rows.length) return renderEmpty('historyRows', 12, '该日期范围暂无历史快照');
    document.getElementById('historyRows').innerHTML = rows.map(r => rowHtml([
      {value:r.date}, {value:r.campaign_id}, {value:r.configured_name, wrap:true}, {value:r.skus},
      {value:stockText(r)}, {value:r.budget_total}, {value:r.spend}, {value:r.order_sum},
      {value:r.orders}, {value:r.spend_share_pct}, {value:decisionText(r.decision)}, {value:reasonText(r.blockers), wrap:true}
    ])).join('');
  } catch (err) {
    renderHistoryTotals([]);
    setText('historySummary', `查询失败：${err.message}`);
    renderEmpty('historyRows', 12, `查询失败：${err.message}`);
  }
}

function historyNumberTotal(rows, field) {
  return rows.reduce((total, row) => total + (hasNumericValue(row[field]) ? Number(row[field]) : 0), 0);
}

function renderHistoryTotals(rows) {
  const spend = historyNumberTotal(rows, 'spend');
  const orderSum = historyNumberTotal(rows, 'order_sum');
  setText('historySnapshotCount', rows.length);
  setText('historyCampaignCount', new Set(rows.map(row => String(row.campaign_id))).size);
  setText('historySpendTotal', rub(spend));
  setText('historyOrderTotal', rub(orderSum));
  setText('historyOrdersTotal', historyNumberTotal(rows, 'orders'));
  setText('historySpendShare', orderSum > 0 ? `${(spend / orderSum * 100).toFixed(2)}%` : '-');
}

function dateBefore(isoDate, days) {
  const value = new Date(`${isoDate}T12:00:00`);
  value.setDate(value.getDate() - days);
  return value.toISOString().slice(0, 10);
}

function setHistoryRange(days) {
  const end = todayKey();
  document.getElementById('historyStartDate').value = dateBefore(end, days - 1);
  document.getElementById('historyEndDate').value = days > 1 ? end : '';
  return loadHistory();
}

function selectHistoryDate() {
  document.getElementById('historyEndDate').value = '';
  return loadHistory();
}

async function loadBids() {
  const data = await api('/api/bids?limit=1000');
  state.bids = data.rows || [];
  const campaignIds = [...new Set(state.bids.map(r => String(r.campaign_id)))];
  if (!state.selectedBidCampaignId || !campaignIds.includes(String(state.selectedBidCampaignId))) {
    state.selectedBidCampaignId = campaignIds[0] || null;
  }
  renderBidCampaigns();
  renderBids();
}

function bidObjectKey(row) {
  return [row.campaign_id, row.nm_id || '', row.placement || '', row.norm_query || ''].join('|');
}

function latestRowsByKey(rows, keyFn) {
  const latest = new Map();
  for (const row of rows) {
    const key = keyFn(row);
    const previous = latest.get(key);
    if (!previous || String(row.checked_at || '').localeCompare(String(previous.checked_at || '')) >= 0) {
      latest.set(key, row);
    }
  }
  return [...latest.values()];
}

function latestBidRows() {
  return latestRowsByKey(state.bids, bidObjectKey);
}

function keywordActionKey(row) {
  return [row.campaign_id, row.nm_id || '', row.norm_query || ''].join('|');
}

function rememberLatestAction(map, action) {
  const key = keywordActionKey(action);
  const previous = map.get(key);
  if (!previous || String(action.checked_at || '').localeCompare(String(previous.checked_at || '')) >= 0) {
    map.set(key, action);
  }
}

function buildBidActionIndexes() {
  const submitted = new Map();
  const disabled = new Map();
  for (const action of state.bidActions) {
    if (action.placement !== 'search' || !action.norm_query || action.success !== 'true') continue;
    if (action.action === 'set_keyword_bid' && action.new_bid !== null && action.new_bid !== undefined) {
      rememberLatestAction(submitted, action);
    }
    if (action.action === 'disable_keyword') {
      rememberLatestAction(disabled, action);
    }
  }
  state.bidActionIndexes = { submitted, disabled };
}

function latestSubmittedBidActionFor(row) {
  return state.bidActionIndexes.submitted.get(keywordActionKey(row)) || null;
}

function latestDisableActionFor(row) {
  return state.bidActionIndexes.disabled.get(keywordActionKey(row)) || null;
}

function keywordEffectFor(row) {
  const effect = bidEffectFor(row);
  if (effect && Object.keys(effect).length) return effect;
  const action = latestSubmittedBidActionFor(row);
  const message = action ? messageObject(action.message) : {};
  return message.bid_effect || {};
}

function historicalBidFor(row) {
  const action = latestSubmittedBidActionFor(row);
  const effect = keywordEffectFor(row);
  if (action) return action.previous_bid;
  if (effect.last_previous_bid !== undefined) return effect.last_previous_bid;
  return '-';
}

function submittedBidFor(row) {
  const action = latestSubmittedBidActionFor(row);
  const effect = keywordEffectFor(row);
  if (action) return action.new_bid;
  if (effect.last_new_bid !== undefined) return effect.last_new_bid;
  return '-';
}

function actionTimeFor(row) {
  const action = latestSubmittedBidActionFor(row);
  const effect = keywordEffectFor(row);
  return (action && action.checked_at) || effect.last_action_at || '-';
}

function isCurrentEnabledKeyword(row) {
  if (row.placement !== 'search' || !row.norm_query) return false;
  const stateValue = String(row.state || '').toLowerCase();
  if (stateValue && stateValue !== 'active') return false;
  const disableAction = latestDisableActionFor(row);
  return !(disableAction && String(disableAction.checked_at || '') >= String(row.checked_at || ''));
}

function selectedBidRows() {
  return latestBidRows().filter(row =>
    String(row.campaign_id) === String(state.selectedBidCampaignId) && isCurrentEnabledKeyword(row)
  );
}

function groupBidCampaigns() {
  const groups = new Map();
  for (const row of latestBidRows()) {
    const id = String(row.campaign_id);
    if (!groups.has(id)) {
      groups.set(id, {
        campaign_id: row.campaign_id, campaign_name: row.campaign_name, latest: row.checked_at,
        search: 0, recommendations: 0, changes: 0, disableCandidates: 0, effectAlerts: 0, monitorOnly: true,
        searchBidActionsToday: 0, recommendationBidActionsToday: 0, disableActions7d: 0
      });
    }
    const group = groups.get(id);
    if (String(row.checked_at || '') > String(group.latest || '')) group.latest = row.checked_at;
    if (isCurrentEnabledKeyword(row)) group.search += 1;
    if (row.placement === 'recommendations') group.recommendations += 1;
    if (row.decision === 'change') group.changes += 1;
    if (isDisableCandidate(row)) group.disableCandidates += 1;
    if (hasEffectAlert(row)) group.effectAlerts += 1;
    if (row.dry_run !== 'true') group.monitorOnly = false;
  }
  for (const action of state.bidActions) {
    if (action.success !== 'true' || action.dry_run !== 'false') continue;
    const group = groups.get(String(action.campaign_id));
    if (!group) continue;
    if (action.action === 'set_keyword_bid' && isTodayAction(action)) group.searchBidActionsToday += 1;
    if (action.action === 'set_recommendation_bid' && isTodayAction(action)) group.recommendationBidActionsToday += 1;
    if (action.action === 'disable_keyword' && isRecentAction(action, 7)) group.disableActions7d += 1;
  }
  return [...groups.values()].sort((a, b) => String(b.latest || '').localeCompare(String(a.latest || '')));
}

function campaignConfigFor(campaignId) {
  return state.campaigns.find(item => String(item.campaign_id) === String(campaignId));
}

function campaignEnabledButton(campaignId) {
  const campaign = campaignConfigFor(campaignId);
  const enabled = campaign ? campaign.enabled !== false : true;
  const label = enabled ? '启用' : '禁用';
  const title = enabled ? '点击停用这个监测计划' : '点击启用这个监测计划';
  return `<button type="button" class="status-button ${enabled ? 'allow' : 'block'}" title="${esc(title)}" onclick="event.stopPropagation(); toggleCampaignEnabled(${Number(campaignId)}, ${enabled})">${esc(label)}</button>`;
}

function campaignEnabledStatus(campaignId) {
  const campaign = campaignConfigFor(campaignId);
  const enabled = campaign ? campaign.enabled !== false : true;
  return `<span class="status-button ${enabled ? 'allow' : 'block'}">${enabled ? '启用' : '禁用'}</span>`;
}

function renderBidCampaigns() {
  renderBidCampaignHeader();
  const groups = groupBidCampaigns();
  if (!groups.length) {
    renderEmpty('bidCampaignRows', bidCampaignColumns().length);
    setText('selectedBidTitle', '计划详情');
    return;
  }
  document.getElementById('bidCampaignRows').innerHTML = groups.map(group => {
    const active = String(group.campaign_id) === String(state.selectedBidCampaignId);
    return `<tr class="clickable-row ${active ? 'active' : ''}" onclick="selectBidCampaign('${esc(group.campaign_id)}')">
      <td>${esc(group.campaign_id)}</td>
      <td class="wrap">${esc(group.campaign_name)}</td>
      <td>${campaignEnabledStatus(group.campaign_id)}</td>
      <td>${esc(group.latest)}</td>
      <td>${esc(group.searchBidActionsToday)}</td>
      <td>${esc(group.recommendationBidActionsToday)}</td>
      <td>${group.disableActions7d ? `<span class="status-button warn">${esc(group.disableActions7d)}</span>` : '<span class="status-button muted">0</span>'}</td>
      <td>${campaignEnabledButton(group.campaign_id)}</td>
    </tr>`;
  }).join('');
  filterTable('bidCampaignRows', document.getElementById('bidCampaignFilter').value);
}

function selectBidCampaign(campaignId) {
  state.selectedBidCampaignId = String(campaignId);
  renderBidCampaigns();
  renderBids();
  renderBidActions();
}

function renderBids() {
  const rows = sortedBidRows(selectedBidRows());
  if (!rows.length) {
    const selected = latestBidRows().find(r => String(r.campaign_id) === String(state.selectedBidCampaignId));
    setText('selectedBidTitle', selected ? `${selected.campaign_id} · ${selected.campaign_name || '当前关键词状态'}` : '当前关键词状态');
    return renderEmpty('bidRows', bidColumns.length, '暂无当前启用关键词');
  }
  const first = rows[0];
  setText('selectedBidTitle', `${first.campaign_id} · ${first.campaign_name || '当前关键词状态'} · 当前关键词状态`);
  document.getElementById('bidRows').innerHTML = rows.map(r => {
    const effect = keywordEffectFor(r);
    return rowHtml([
      {value:r.norm_query, wrap:true},
      {value:r.current_bid},
      {value:r.grade},
      {value:currentRBandFor(r)},
      {value:historicalBidFor(r)},
      {value:submittedBidFor(r)},
      {value:effectStatusBadge(effect), html:true},
      {value:effect && effect.score !== undefined ? effect.score : '-'},
      {value:r.checked_at},
      {value:actionTimeFor(r)},
      {value:r.dry_run === 'true' ? 'monitor-only' : 'apply'}
    ]);
  }).join('');
  filterTable('bidRows', document.getElementById('bidFilter').value);
}

async function loadBidActions() {
  const data = await api('/api/bid-actions?limit=1000');
  state.bidActions = data.rows || [];
  buildBidActionIndexes();
  if (state.bids.length) {
    renderBidCampaigns();
    renderBids();
  }
  renderBidActions();
}

function renderBidActions() {
  const rows = state.bidActions.filter(r => !state.selectedBidCampaignId || String(r.campaign_id) === String(state.selectedBidCampaignId));
  if (!rows.length) return renderEmpty('bidActionRows', 13);
  document.getElementById('bidActionRows').innerHTML = rows.map(r => rowHtml([
    {value:r.checked_at}, {value:r.rule_name}, {value:actionText(r.action)}, {value:r.campaign_id}, {value:r.campaign_name, wrap:true},
    {value:r.nm_id}, {value:r.norm_query || r.placement, wrap:true}, {value:r.previous_bid},
    {value:r.new_bid}, {value:targetBandFromMessage(r.message)}, {value:r.delta}, {value:successText(r.success)}, {value:messageText(r.message), wrap:true}
  ])).join('');
  filterTable('bidActionRows', document.getElementById('bidActionFilter').value);
}

async function loadAudit() {
  const data = await api('/api/audit?limit=240');
  state.audit = data.rows || [];
  const auditRowsNode = document.getElementById('auditRows');
  const configAuditRowsNode = document.getElementById('configAuditRows');
  if (!state.audit.length) {
    if (auditRowsNode) renderEmpty('auditRows', 11);
    if (configAuditRowsNode) renderEmpty('configAuditRows', 5);
    return;
  }
  if (auditRowsNode) {
    auditRowsNode.innerHTML = state.audit.map(auditRow).join('');
    const auditFilter = document.getElementById('auditFilter');
    filterTable('auditRows', auditFilter ? auditFilter.value : '');
  }
  const configRows = state.audit.filter(r => String(r.action_type || r.action || '').includes('config') || String(r.action_type || '').includes('whitelist'));
  if (!configAuditRowsNode) return;
  if (!configRows.length) renderEmpty('configAuditRows', 5);
  else configAuditRowsNode.innerHTML = configRows.map(r => rowHtml([
    {value:r.created_at || r.checked_at}, {value:r.action_type || r.action}, {value:r.status || successText(r.success)},
    {value:r.approval_status || '-'}, {value:r.requested_value_json || r.message, wrap:true}
  ])).join('');
}

function auditRow(r) {
  return rowHtml([
    {value:r.created_at || r.checked_at}, {value:r.source}, {value:r.action_type || r.action},
    {value:r.campaign_id}, {value:r.nm_id}, {value:r.placement}, {value:r.norm_query, wrap:true},
    {value:r.status || successText(r.success)}, {value:r.approval_status || '-'}, {value:r.dry_run},
    {value:r.requested_value_json || r.final_value_json || r.message, wrap:true}
  ]);
}

async function loadConfigSummary() {
  const data = await api('/api/config-summary');
  setPill('configValidation', data.validation.ok ? '配置校验通过' : '配置异常', data.validation.ok);
  if (!data.validation.ok) setText('configValidation', data.validation.error);
  renderKv('budgetRules', data.budget_rules);
  renderKv('bidRules', data.bid_rules);
  renderKv('safetyRules', data.safety);
  if (!data.campaigns.length) renderEmpty('configCampaignRows', 4);
  else document.getElementById('configCampaignRows').innerHTML = data.campaigns.map(r => rowHtml([
    {value:r.id}, {value:r.name, wrap:true}, {value:r.enabled ? '是' : '否'}, {value:r.auto_start_zero_budget ? '是' : '否'}
  ])).join('');
}

function renderKv(id, data) {
  const node = document.getElementById(id);
  node.innerHTML = Object.entries(data || {}).map(([key, value]) => `<dt>${esc(key)}</dt><dd>${esc(value)}</dd>`).join('');
}

function openAddCampaignModal() {
  document.getElementById('configMessage').textContent = '';
  document.getElementById('newCampaignId').value = '';
  document.getElementById('newCampaignName').value = '';
  document.getElementById('newAutoStart').checked = true;
  document.getElementById('addCampaignModal').classList.add('open');
  document.getElementById('newCampaignId').focus();
}

function closeAddCampaignModal() {
  document.getElementById('addCampaignModal').classList.remove('open');
}

async function addCampaign() {
  const msg = document.getElementById('configMessage');
  msg.textContent = '正在验证并保存...';
  try {
    const campaignId = Number(document.getElementById('newCampaignId').value);
    const name = document.getElementById('newCampaignName').value;
    const autoStart = document.getElementById('newAutoStart').checked;
    await postApi('/api/campaigns/add', {id: campaignId, name, auto_start_zero_budget: autoStart});
    msg.textContent = '已添加，并写入配置修改审计';
    await loadAll();
    setTimeout(closeAddCampaignModal, 500);
  } catch (err) {
    msg.textContent = err.message;
  }
}

function switchView(id) {
  document.querySelectorAll('.view').forEach(v => v.classList.toggle('active', v.id === id));
  document.querySelectorAll('.nav button').forEach(b => b.classList.toggle('active', b.dataset.view === id));
  const labels = {overview:'首页总览', budget:'预算维护', bids:'出价监控', config:'配置状态'};
  setText('pageTitle', labels[id] || '首页总览');
}

async function loadAll() {
  await Promise.all([loadStatus(), loadCampaigns(), loadActions(), loadHistory(), loadBids(), loadBidActions(), loadAudit(), loadConfigSummary()]);
  setText('lastRefresh', new Date().toLocaleTimeString());
}

document.querySelectorAll('.nav button').forEach(button => button.addEventListener('click', () => switchView(button.dataset.view)));
document.querySelectorAll('[data-filter-table]').forEach(input => input.addEventListener('input', () => filterTable(input.dataset.filterTable, input.value)));
document.getElementById('historyStartDate').valueAsDate = new Date();
document.getElementById('historyStartDate').addEventListener('change', selectHistoryDate);
document.getElementById('historyEndDate').addEventListener('change', loadHistory);
renderBidCampaignHeader();
renderBidHeader();
loadAll().catch(err => console.error(err));
setInterval(() => loadAll().catch(err => console.error(err)), 15000);
</script>
</body>
</html>"""


def db_connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def latest_checks_by_campaign() -> dict[int, dict]:
    if not DB_PATH.exists():
        return {}
    with db_connect() as db:
        return latest_budget_checks_by_campaign(db)


def read_json_body(handler: BaseHTTPRequestHandler) -> dict:
    try:
        length = int(handler.headers.get("Content-Length", "0") or "0")
    except ValueError as exc:
        raise ValueError("invalid Content-Length") from exc
    if length < 0 or length > MAX_JSON_BODY_BYTES:
        raise ValueError("request body too large")
    raw = handler.rfile.read(length).decode("utf-8") if length else "{}"
    body = json.loads(raw or "{}")
    if not isinstance(body, dict):
        raise ValueError("JSON body must be an object")
    return body


def parse_limit(query: str, default: int, maximum: int) -> int:
    params = parse_qs(query)
    raw = params.get("limit", [str(default)])[0]
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("limit must be an integer") from exc
    if value <= 0:
        raise ValueError("limit must be positive")
    return min(value, maximum)


def parse_history_date_range(query: str) -> tuple[str, str]:
    params = parse_qs(query)
    legacy_day = params.get("date", [None])[0]
    start = params.get("start", [None])[0]
    end = params.get("end", [None])[0]
    if legacy_day and (start or end):
        raise ValueError("date cannot be combined with start or end")
    if legacy_day:
        start = legacy_day
        end = legacy_day
    elif start or end:
        start = start or end
        end = end or start
    else:
        start = today_string()
        end = start
    try:
        start_date = datetime.strptime(str(start), "%Y-%m-%d").date()
        end_date = datetime.strptime(str(end), "%Y-%m-%d").date()
    except (TypeError, ValueError) as exc:
        raise ValueError("history dates must use YYYY-MM-DD") from exc
    if end_date < start_date:
        raise ValueError("history end date cannot be earlier than start date")
    if (end_date - start_date).days > 365:
        raise ValueError("history date range cannot exceed 366 days")
    return start_date.isoformat(), end_date.isoformat()


def header_matches_host(handler: BaseHTTPRequestHandler, value: str | None) -> bool:
    if not value:
        return True
    parsed = urlparse(value)
    return bool(parsed.scheme and parsed.netloc) and parsed.netloc == handler.headers.get("Host", "")


def require_dashboard_write_access(handler: BaseHTTPRequestHandler, query: str) -> None:
    client_host = handler.client_address[0] if handler.client_address else ""
    if client_host not in LOCAL_CLIENTS:
        raise PermissionError("dashboard write access is local only")
    if not header_matches_host(handler, handler.headers.get("Origin")):
        raise PermissionError("cross-origin dashboard write blocked")
    if not header_matches_host(handler, handler.headers.get("Referer")):
        raise PermissionError("cross-origin dashboard write blocked")
    expected_key = os.environ.get("WB_DASHBOARD_API_KEY")
    provided_key = handler.headers.get("X-WB-Dashboard-Key") or parse_qs(query).get("api_key", [None])[0]
    try:
        require_local_api_key(expected_key, provided_key)
    except ApiAuthError as exc:
        raise PermissionError(str(exc)) from exc


def save_config(config: dict) -> None:
    write_config_atomic(config, CONFIG_PATH, ROOT / "logs" / "config_backups")


def record_config_request(
    action_type: str,
    campaign_id: int | None,
    previous_value: dict | None,
    requested_value: dict | None,
    reason: str,
) -> int:
    with db_connect() as db:
        return record_action_request(
            db,
            ActionRequest(
                action_type=action_type,
                source="web",
                requested_by="local_user",
                scope_type="campaign_whitelist",
                scope_id=str(campaign_id or ""),
                campaign_id=campaign_id,
                previous_value_json=previous_value,
                requested_value_json=requested_value,
                reason=reason,
                rule_name="config_service",
                dry_run=False,
                requires_approval=False,
                approval_status="not_required",
            ),
            status="requested",
        )


def record_config_event(request_id: int, action_type: str, campaign_id: int | None, status: str, message: str) -> None:
    with db_connect() as db:
        record_audit_event(
            db,
            AuditEvent(
                action_request_id=request_id,
                event_type="config_saved",
                status=status,
                message=message,
                payload_json={"campaign_id": campaign_id, "action_type": action_type},
                actor="web",
            ),
        )


def save_config_change(
    config: dict,
    action_type: str,
    campaign_id: int | None,
    previous_value: dict | None,
    requested_value: dict | None,
    reason: str,
) -> None:
    validate_config(config)
    request_id = record_config_request(action_type, campaign_id, previous_value, requested_value, reason)
    try:
        save_config(config)
    except Exception as exc:
        try:
            record_config_event(request_id, action_type, campaign_id, "failed", f"config_save_failed: {exc}")
        except Exception:
            pass
        raise
    record_config_event(request_id, action_type, campaign_id, "applied", reason)


def validate_campaign_with_api(campaign_id: int) -> dict:
    load_dotenv(ROOT / ".env")
    token = os.environ.get("WB_API_TOKEN")
    if not token:
        raise ValueError("WB_API_TOKEN 未配置，无法验证计划ID")
    with api_request_context("web"):
        return validate_campaign_exists(token, campaign_id)


def today_string() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def table_exists(db: sqlite3.Connection, table_name: str) -> bool:
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    ).fetchone()
    return row is not None


def heartbeat_info(path: Path, threshold_seconds: int) -> dict:
    value = path.read_text(encoding="utf-8").strip() if path.exists() else ""
    age = int(time.time() - path.stat().st_mtime) if path.exists() else None
    return {
        "value": value,
        "age_seconds": age,
        "threshold_seconds": threshold_seconds,
        "ok": age is not None and age <= threshold_seconds,
    }


def token_status() -> tuple[bool, str]:
    if os.environ.get("WB_API_TOKEN"):
        return True, "环境变量"
    env_path = ROOT / ".env"
    if not env_path.exists():
        return False, "未配置"
    try:
        with env_path.open("r", encoding="utf-8-sig") as f:
            for line in f:
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or "=" not in stripped:
                    continue
                key, value = stripped.split("=", 1)
                if key.strip() == "WB_API_TOKEN" and value.strip().strip('"').strip("'"):
                    return True, ".env"
    except OSError:
        return False, ".env 读取失败"
    return False, "未配置"


def sorted_recent(rows: list[dict], limit: int) -> list[dict]:
    def key(row: dict) -> str:
        return str(row.get("created_at") or row.get("checked_at") or "")

    return sorted(rows, key=key, reverse=True)[:limit]


def recent_failures(limit: int = 8) -> list[dict]:
    if not DB_PATH.exists():
        return []
    rows: list[dict] = []
    with db_connect() as db:
        if table_exists(db, "actions"):
            budget_rows = db.execute(
                """
                SELECT checked_at, 'budget' AS source, campaign_id, action, message
                FROM actions
                WHERE COALESCE(success, '') != 'true'
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(budget_rows))
        if table_exists(db, "bid_actions"):
            bid_rows = db.execute(
                """
                SELECT checked_at, 'bid' AS source, campaign_id, action, message
                FROM bid_actions
                WHERE COALESCE(success, '') != 'true'
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(bid_rows))
        if table_exists(db, "system_events"):
            event_rows = db.execute(
                """
                SELECT checked_at, 'system' AS source, '' AS campaign_id, level AS action, message
                FROM system_events
                WHERE level IN ('warning', 'error')
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(event_rows))
    return sorted_recent(rows, limit)


def high_risk_actions(limit: int = 8) -> list[dict]:
    if not DB_PATH.exists():
        return []
    rows: list[dict] = []
    with db_connect() as db:
        if table_exists(db, "action_requests"):
            request_rows = db.execute(
                """
                SELECT created_at, source, action_type, campaign_id, nm_id, placement,
                       norm_query, status, approval_status, dry_run, requested_value_json
                FROM action_requests
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(request_rows))
        if table_exists(db, "actions"):
            budget_rows = db.execute(
                """
                SELECT checked_at, 'legacy_budget' AS source,
                       CASE
                         WHEN action = 'topup' THEN 'budget_topup'
                         WHEN action LIKE 'start%' THEN 'campaign_start'
                         ELSE action
                       END AS action_type,
                       campaign_id, '' AS nm_id, '' AS placement, '' AS norm_query,
                       success AS status, '' AS approval_status, dry_run, message AS requested_value_json
                FROM actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(budget_rows))
        if table_exists(db, "bid_actions"):
            bid_rows = db.execute(
                """
                SELECT checked_at, 'legacy_bid' AS source, action AS action_type,
                       campaign_id, nm_id, placement, norm_query, success AS status,
                       '' AS approval_status, dry_run, message AS requested_value_json
                FROM bid_actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            rows.extend(rows_to_dicts(bid_rows))
    return sorted_recent(rows, limit)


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
                self.send_json({"ok": True, "config": read_config(CONFIG_PATH)})
            elif parsed.path == "/api/bids":
                self.handle_bids(parsed.query)
            elif parsed.path == "/api/bid-actions":
                self.handle_bid_actions(parsed.query)
            elif parsed.path == "/api/audit":
                self.handle_audit(parsed.query)
            elif parsed.path == "/api/config-summary":
                self.handle_config_summary()
            else:
                self.send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_message("GET %s failed: %s", parsed.path, exc)
            self.send_json({"ok": False, "error": "internal server error"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        try:
            require_dashboard_write_access(self, parsed.query)
            if parsed.path == "/api/campaigns/add":
                self.handle_add_campaign()
            elif parsed.path == "/api/campaigns/update":
                self.handle_update_campaign()
            elif parsed.path == "/api/campaigns/delete":
                self.handle_delete_campaign()
            else:
                self.send_json({"ok": False, "error": "not found"}, HTTPStatus.NOT_FOUND)
        except PermissionError as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.FORBIDDEN)
        except ValueError as exc:
            self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self.log_message("POST %s failed: %s", parsed.path, exc)
            self.send_json({"ok": False, "error": "internal server error"}, HTTPStatus.INTERNAL_SERVER_ERROR)

    def handle_status(self) -> None:
        config = read_config(CONFIG_PATH)
        threshold = int(config.get("rules", {}).get("heartbeat_stale_seconds", 600))
        bid_threshold = int(config.get("bid_automation", {}).get("heartbeat_stale_seconds", 2700))
        today = today_string()
        amount = 0
        count = 0
        bid_action_count = 0
        if DB_PATH.exists():
            with db_connect() as db:
                if table_exists(db, "actions"):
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
                if table_exists(db, "bid_actions"):
                    row = db.execute(
                        """
                        SELECT COUNT(*) AS count
                        FROM bid_actions
                        WHERE action_date = ?
                          AND success = 'true'
                          AND dry_run = 'false'
                        """,
                        (today,),
                    ).fetchone()
                    bid_action_count = row["count"]
        total_campaigns = len(config.get("campaigns", []))
        enabled_campaigns = len([c for c in config.get("campaigns", []) if c.get("enabled", True)])
        token_configured, token_source = token_status()
        budget_heartbeat = heartbeat_info(HEARTBEAT_PATH, threshold)
        bid_heartbeat = heartbeat_info(BID_HEARTBEAT_PATH, bid_threshold)
        self.send_json({
            "ok": True,
            "today": today,
            "heartbeat": budget_heartbeat["value"],
            "heartbeat_age_seconds": budget_heartbeat["age_seconds"],
            "heartbeat_ok": budget_heartbeat["ok"],
            "budget_heartbeat": budget_heartbeat,
            "bid_heartbeat": bid_heartbeat,
            "today_topup_amount": amount,
            "today_topup_count": count,
            "today_bid_action_count": bid_action_count,
            "total_campaigns": total_campaigns,
            "enabled_campaigns": enabled_campaigns,
            "dry_run": bool(config.get("dry_run")),
            "allow_apply_all_campaigns": bool(config.get("bid_automation", {}).get("allow_apply_all_campaigns", False)),
            "token_configured": token_configured,
            "token_source": token_source,
            "recent_failures": recent_failures(),
            "high_risk_actions": high_risk_actions(),
        })

    def handle_campaigns(self) -> None:
        config = read_config(CONFIG_PATH)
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
        limit = parse_limit(query, 100, 500)
        if not DB_PATH.exists():
            self.send_json({"ok": True, "rows": []})
            return
        with db_connect() as db:
            if not table_exists(db, "actions"):
                self.send_json({"ok": True, "rows": []})
                return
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
        start, end = parse_history_date_range(query)
        if not DB_PATH.exists():
            self.send_json({"ok": True, "start": start, "end": end, "rows": []})
            return
        with db_connect() as db:
            if not table_exists(db, "daily_campaign_history"):
                self.send_json({"ok": True, "start": start, "end": end, "rows": []})
                return
            rows = db.execute(
                """
                SELECT date, campaign_id, configured_name, skus, quantity, quantity_full, budget_total, spend,
                       order_sum, orders, spend_share_pct, decision, blockers
                FROM daily_campaign_history
                WHERE date BETWEEN ? AND ?
                ORDER BY date DESC, campaign_id DESC
                """,
                (start, end),
            ).fetchall()
        self.send_json({"ok": True, "start": start, "end": end, "rows": rows_to_dicts(rows)})

    def handle_bids(self, query: str) -> None:
        limit = parse_limit(query, 300, 1000)
        if not DB_PATH.exists():
            self.send_json({"ok": True, "rows": []})
            return
        with db_connect() as db:
            if not table_exists(db, "bid_checks"):
                self.send_json({"ok": True, "rows": []})
                return
            rows = db.execute(
                """
                SELECT checked_at, date, rule_name, campaign_id, campaign_name, nm_id, placement,
                       norm_query, state, current_bid, target_bid, delta, score, grade, decision, reason,
                       r50, r61, r76, search_competitive, search_leader, search_top2, stats_json, dry_run
                FROM bid_checks
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        self.send_json({"ok": True, "rows": rows_to_dicts(rows)})

    def handle_bid_actions(self, query: str) -> None:
        limit = parse_limit(query, 200, 1000)
        if not DB_PATH.exists():
            self.send_json({"ok": True, "rows": []})
            return
        with db_connect() as db:
            if not table_exists(db, "bid_actions"):
                self.send_json({"ok": True, "rows": []})
                return
            rows = db.execute(
                """
                SELECT action_date, checked_at, rule_name, campaign_id, campaign_name, nm_id,
                       placement, norm_query, action, previous_bid, new_bid, delta, dry_run,
                       success, message
                FROM bid_actions
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        self.send_json({"ok": True, "rows": rows_to_dicts(rows)})

    def handle_audit(self, query: str) -> None:
        limit = parse_limit(query, 200, 1000)
        rows = high_risk_actions(limit)
        self.send_json({"ok": True, "rows": rows})

    def handle_config_summary(self) -> None:
        config = read_config(CONFIG_PATH)
        validation = {"ok": True, "error": ""}
        try:
            validate_config(config)
        except (ConfigValidationError, ValueError) as exc:
            validation = {"ok": False, "error": str(exc)}

        rules = config.get("rules", {})
        bid_rules = config.get("bid_automation", {})
        token_configured, token_source = token_status()
        summary = {
            "ok": True,
            "validation": validation,
            "budget_rules": {
                "单次充值": rules.get("topup_amount", "-"),
                "余额触发线": rules.get("budget_trigger_lt", "-"),
                "库存阈值": rules.get("stock_min", "-"),
                "付费占比阈值": f"{rules.get('spend_share_lt_pct', '-')}%",
                "无订单消耗上限": rules.get("no_order_spend_plus_topup_lt", "-"),
                "账户每日上限": rules.get("account_daily_topup_limit", "-"),
                "单计划每日上限": rules.get("campaign_daily_topup_limit", "-"),
                "单计划每日次数": rules.get("campaign_daily_topup_count_limit", "-"),
            },
            "bid_rules": {
                "监控间隔": f"{bid_rules.get('monitor_interval_seconds', '-')}s",
                "关键词最低出价": bid_rules.get("keyword_min_bid", "-"),
                "关键词冷却": f"{bid_rules.get('keyword_cooldown_seconds', '-')}s",
                "关键词每日次数": bid_rules.get("keyword_daily_change_limit", "-"),
                "关键词普通/安全/硬上限": (
                    f"{bid_rules.get('keyword_daily_normal_change_limit', '-')}/"
                    f"{bid_rules.get('keyword_daily_safety_change_limit', '-')}/"
                    f"{bid_rules.get('keyword_daily_hard_write_limit', '-')}"
                ),
                "关键词写价间隔": f"{bid_rules.get('keyword_write_delay_seconds', '-')}s",
                "关键词提前调整": f"{bid_rules.get('keyword_early_adjustment_min_delta', '-')}/{bid_rules.get('keyword_early_adjustment_min_pct', '-')}%",
                "B词R76最低分": bid_rules.get("keyword_b_r76_min_score", "-"),
                "C词R61最低分": bid_rules.get("keyword_c_r61_min_score", "-"),
                "效果评分开关": str(bool(bid_rules.get("keyword_effect_enabled", False))),
                "效果观察窗口": f"{bid_rules.get('keyword_effect_min_hours', '-')}h",
                "降档锁定时间": f"{bid_rules.get('keyword_effect_lockout_hours', '-')}h",
                "效果最低点击": bid_rules.get("keyword_effect_min_clicks", "-"),
                "A/B/C/D效果点击": (
                    f"{bid_rules.get('keyword_effect_a_r76_min_clicks', '-')}/"
                    f"{bid_rules.get('keyword_effect_b_r76_min_clicks', '-')}/"
                    f"{bid_rules.get('keyword_effect_c_r61_min_clicks', '-')}/"
                    f"{bid_rules.get('keyword_effect_d_r50_min_clicks', '-')}"
                ),
                "关键词禁用开关": str(bool(bid_rules.get("keyword_disable_enabled", False))),
                "禁用最低浏览/点击": f"{bid_rules.get('keyword_disable_min_views', '-')}/{bid_rules.get('keyword_disable_min_clicks', '-')}",
                "推荐位步长": bid_rules.get("recommendation_step", "-"),
                "推荐位最大步长": bid_rules.get("recommendation_max_step", "-"),
                "推荐位每日次数": bid_rules.get("recommendation_daily_change_limit", "-"),
                "推荐位观察最大时长": f"{bid_rules.get('recommendation_observation_max_total_hours', '-')}h",
                "推荐位观察最多延长": bid_rules.get("recommendation_observation_max_extensions", "-"),
            },
            "safety": {
                "预算 dry_run": str(bool(config.get("dry_run"))),
                "允许 apply 全部计划": str(bool(bid_rules.get("allow_apply_all_campaigns", False))),
                "Token 状态": token_source if token_configured else "未配置",
                "预算心跳阈值": f"{rules.get('heartbeat_stale_seconds', '-')}s",
                "出价心跳阈值": "2700s",
                "配置文件": str(CONFIG_PATH.name),
            },
            "campaigns": [
                {
                    "id": item.get("id"),
                    "name": item.get("name", ""),
                    "enabled": item.get("enabled", True),
                    "auto_start_zero_budget": item.get("auto_start_zero_budget", False),
                }
                for item in config.get("campaigns", [])
            ],
        }
        self.send_json(summary)

    def handle_add_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        if campaign_id <= 0:
            raise ValueError("计划ID必须是数字")

        config = read_config(CONFIG_PATH)
        if any(int(c["id"]) == campaign_id for c in config.get("campaigns", [])):
            raise ValueError("这个计划已经在白名单里")

        advert = validate_campaign_with_api(campaign_id)
        api_name = campaign_name(advert)
        name = (body.get("name") or api_name or str(campaign_id)).strip()
        with CONFIG_WRITE_LOCK:
            config = read_config(CONFIG_PATH)
            if any(int(c["id"]) == campaign_id for c in config.get("campaigns", [])):
                raise ValueError("campaign already exists")
            campaign = {
                "id": campaign_id,
                "name": name,
                "enabled": True,
                "auto_start_zero_budget": bool(body.get("auto_start_zero_budget", True)),
            }
            config.setdefault("campaigns", []).append(campaign)
            save_config_change(
                config,
                "campaign_whitelist_add",
                campaign_id,
                None,
                dict(campaign),
                "web_add_campaign_whitelist",
            )
        self.send_json({"ok": True, "campaign": campaign})

    def handle_update_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        with CONFIG_WRITE_LOCK:
            config = read_config(CONFIG_PATH)
            for campaign in config.get("campaigns", []):
                if int(campaign["id"]) != campaign_id:
                    continue
                previous = dict(campaign)
                if "enabled" in body:
                    campaign["enabled"] = bool(body["enabled"])
                if "auto_start_zero_budget" in body:
                    campaign["auto_start_zero_budget"] = bool(body["auto_start_zero_budget"])
                if "name" in body and str(body["name"]).strip():
                    campaign["name"] = str(body["name"]).strip()
                save_config_change(
                    config,
                    "campaign_whitelist_update",
                    campaign_id,
                    previous,
                    dict(campaign),
                    "web_update_campaign_whitelist",
                )
                self.send_json({"ok": True, "campaign": campaign})
                return
        raise ValueError("计划不在白名单里")

    def handle_delete_campaign(self) -> None:
        body = read_json_body(self)
        campaign_id = int(body.get("id") or 0)
        config = read_config(CONFIG_PATH)
        before = len(config.get("campaigns", []))
        deleted = next((dict(c) for c in config.get("campaigns", []) if int(c["id"]) == campaign_id), None)
        config["campaigns"] = [c for c in config.get("campaigns", []) if int(c["id"]) != campaign_id]
        if len(config["campaigns"]) == before:
            raise ValueError("计划不在白名单里")
        save_config(config)
        record_config_change(
            "campaign_whitelist_delete",
            campaign_id,
            deleted,
            None,
            "web_delete_campaign_whitelist",
        )
        self.send_json({"ok": True})


def _locked_handle_delete_campaign(self: DashboardHandler) -> None:
    body = read_json_body(self)
    campaign_id = int(body.get("id") or 0)
    with CONFIG_WRITE_LOCK:
        config = read_config(CONFIG_PATH)
        before = len(config.get("campaigns", []))
        deleted = next((dict(c) for c in config.get("campaigns", []) if int(c["id"]) == campaign_id), None)
        config["campaigns"] = [c for c in config.get("campaigns", []) if int(c["id"]) != campaign_id]
        if len(config["campaigns"]) == before:
            raise ValueError("campaign is not in whitelist")
        save_config_change(
            config,
            "campaign_whitelist_delete",
            campaign_id,
            deleted,
            None,
            "web_delete_campaign_whitelist",
        )
    self.send_json({"ok": True})


DashboardHandler.handle_delete_campaign = _locked_handle_delete_campaign


def main() -> None:
    host = "127.0.0.1"
    port = int(os.environ.get("WB_DASHBOARD_PORT", "8787"))
    server = ThreadingHTTPServer((host, port), DashboardHandler)
    print(f"WB dashboard listening on http://{host}:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
