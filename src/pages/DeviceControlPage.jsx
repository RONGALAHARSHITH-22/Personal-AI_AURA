import React, { useEffect, useState } from 'react';
import {
  Square,
  RefreshCw,
  HeartPulse,
  Shield,
  FolderPlus,
  Search,
  Wrench,
} from 'lucide-react';
import { auraApi, deviceControlDisabled } from '../services/AuraApi';
import HealthAlertDialog from '../components/HealthAlertDialog';

export default function DeviceControlPage({ onRunTool, onStopAll }) {
  const [telemetry, setTelemetry] = useState(null);
  const [health, setHealth] = useState(null);
  const [incidents, setIncidents] = useState([]);
  const [analysis, setAnalysis] = useState(null);
  const [auditLogs, setAuditLogs] = useState([]);
  const [searchQuery, setSearchQuery] = useState('');
  const [folderName, setFolderName] = useState('');
  const [statusMsg, setStatusMsg] = useState('');
  const [capabilities, setCapabilities] = useState([]);
  const [capSearch, setCapSearch] = useState('');
  const [capLevel, setCapLevel] = useState('ALL');
  const [scanning, setScanning] = useState(false);
  const [latestScan, setLatestScan] = useState(null);
  const [showScanDialog, setShowScanDialog] = useState(false);

  const handleScanDevice = async () => {
    if (scanning) return;
    setScanning(true);
    setStatusMsg('Running read-only health, security, driver, and system scan…');
    try {
      const res = await auraApi.deviceScan();
      setLatestScan(res);
      const activeCount = res.summary?.active ?? 0;
      setStatusMsg(`Scan complete: ${activeCount} active finding(s).`);
      if (activeCount > 0) setShowScanDialog(true);
      loadAll();
    } catch (err) {
      setStatusMsg(`Scan failed: ${err?.message || 'unknown error'}`);
    } finally {
      setScanning(false);
    }
  };

  const loadAll = async () => {
    try {
      const [sys, h, inc, aud, caps, sc] = await Promise.all([
        auraApi.systemInfo(),
        auraApi.fullHealth(),
        auraApi.incidents(),
        auraApi.auditLogs(),
        auraApi.deviceCapabilities(),
        auraApi.deviceScanLatest().catch(() => ({ scan: null })),
      ]);
      setTelemetry(sys);
      setHealth(h);
      setIncidents(inc.incidents || []);
      setAuditLogs(aud.logs || []);
      setCapabilities(caps.capabilities || []);
      if (sc?.scan) setLatestScan(sc.scan);
    } catch (_e) {}
  };

  useEffect(() => {
    loadAll();
  }, []);

  const handleAnalyze = async () => {
    const res = await auraApi.analyzeIncidents().catch(() => null);
    if (res) setAnalysis(res);
  };

  const handleRecoverDb = async () => {
    const res = await auraApi.recoverComponent('database').catch(() => null);
    setStatusMsg(res ? `Database recovery: ${res.status}` : 'Recovery request failed.');
    loadAll();
  };

  const quickRun = async (step) => {
    const res = await onRunTool(step);
    if (res?.spoken) setStatusMsg(res.spoken);
    loadAll();
  };

  return (
    <div className="page-container">
      <div className="row-between">
        <div>
          <h2 style={{ fontSize: 18, fontWeight: 600 }}>Device Control & Health</h2>
          <p className="muted">Operate your computer with READ / CONTROL / ADMIN permissions and monitor self-healing status.</p>
        </div>
        <div className="row">
          {!deviceControlDisabled && (
            <button className="btn btn-primary" disabled={scanning} onClick={handleScanDevice}>
              <Shield size={14} /> {scanning ? 'Scanning…' : 'Scan Device'}
            </button>
          )}
          {latestScan?.summary?.active > 0 && (
            <button className="btn" onClick={() => setShowScanDialog(true)}>
              {latestScan.summary.active} Finding(s)
            </button>
          )}
          <button className="btn" onClick={loadAll}>
            <RefreshCw size={14} /> Refresh
          </button>
          <button className="btn btn-danger" onClick={onStopAll}>
            <Square size={13} /> Emergency STOP
          </button>
        </div>
      </div>

      {showScanDialog && latestScan?.findings && (
        <HealthAlertDialog
          findings={latestScan.findings}
          onClose={() => setShowScanDialog(false)}
          onResolved={async () => {
            const sc = await auraApi.deviceScanLatest().catch(() => ({ scan: null }));
            if (sc?.scan) setLatestScan(sc.scan);
            loadAll();
          }}
        />
      )}

      {deviceControlDisabled && (
        <div className="card" style={{ borderColor: 'var(--warn)', background: 'var(--warn-soft)' }}>
          <strong>Desktop build required for device control.</strong>
          <div className="muted" style={{ color: 'var(--text)', marginTop: 4 }}>
            This hosted web preview does not control your local Windows device. Install the AURA Windows desktop app to enable device tools.
          </div>
        </div>
      )}

      {statusMsg && (
        <div className="card" style={{ padding: '10px 14px', borderColor: 'var(--accent)' }}>
          {statusMsg}
        </div>
      )}

      {/* System Telemetry Summary */}
      <div className="grid-3">
        <div className="card">
          <div className="muted">CPU</div>
          <div style={{ fontSize: 22, fontWeight: 600 }}>{telemetry ? `${telemetry.cpuPercent}%` : '—'}</div>
        </div>
        <div className="card">
          <div className="muted">Memory</div>
          <div style={{ fontSize: 22, fontWeight: 600 }}>
            {telemetry?.memory ? `${telemetry.memory.percentUsed}%` : '—'}
          </div>
        </div>
        <div className="card">
          <div className="muted">Battery</div>
          <div style={{ fontSize: 22, fontWeight: 600 }}>
            {telemetry?.battery?.percent !== null && telemetry?.battery?.percent !== undefined
              ? `${telemetry.battery.percent}%`
              : 'Desktop / N/A'}
          </div>
        </div>
      </div>

      {/* Permission-tiered Actions */}
      {!deviceControlDisabled && (
      <>
      <div className="card">
        <div className="card-title">
          <span className="row">
            <Shield size={15} /> Read actions
          </span>
          <span className="badge badge-read">READ</span>
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button className="btn" onClick={() => quickRun({ tool: 'get_battery', description: 'Check battery percentage', permission: 'READ' })}>
            Battery status
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'system_diagnostics', description: 'Run system diagnostics', permission: 'READ' })}>
            System diagnostics
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'list_windows', description: 'List open windows', permission: 'READ' })}>
            Open windows
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'get_processes', description: 'List top running processes', permission: 'READ', params: { limit: 10 } })}>
            Top processes
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'organize_desktop_preview', description: 'Preview organizing Desktop files', permission: 'READ' })}>
            Preview Desktop cleanup
          </button>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <input
            className="input"
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
            placeholder="Find file in Downloads (e.g. invoice, pdf)…"
          />
          <button
            className="btn"
            onClick={() =>
              quickRun({
                tool: 'find_files',
                description: `Find '${searchQuery || 'recent files'}' in Downloads`,
                permission: 'READ',
                params: { query: searchQuery, folder: 'downloads' },
              })
            }
          >
            <Search size={14} /> Find
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Control actions</span>
          <span className="badge badge-control">CONTROL</span>
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button className="btn" onClick={() => quickRun({ tool: 'open_application', description: 'Open Chrome', permission: 'CONTROL', params: { app: 'chrome' } })}>
            Open Chrome
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'open_application', description: 'Open Spotify', permission: 'CONTROL', params: { app: 'spotify' } })}>
            Open Spotify
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'open_application', description: 'Open Antigravity', permission: 'CONTROL', params: { app: 'antigravity' } })}>
            Open Antigravity
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'open_application', description: 'Open Task Manager', permission: 'CONTROL', params: { app: 'task manager' } })}>
            Task Manager
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'open_website', description: 'Open YouTube', permission: 'CONTROL', params: { url: 'youtube' } })}>
            Open YouTube
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'take_screenshot', description: 'Take a screenshot', permission: 'CONTROL' })}>
            Screenshot
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'media_control', description: 'Increase volume', permission: 'CONTROL', params: { action: 'volume_up', steps: 3 } })}>
            Volume +
          </button>
          <button className="btn" onClick={() => quickRun({ tool: 'media_control', description: 'Toggle mute', permission: 'CONTROL', params: { action: 'mute' } })}>
            Mute / Unmute
          </button>
        </div>
        <div className="row" style={{ marginTop: 12 }}>
          <input
            className="input"
            value={folderName}
            onChange={(e) => setFolderName(e.target.value)}
            placeholder="New folder name on Desktop…"
          />
          <button
            className="btn"
            disabled={!folderName.trim()}
            onClick={() => {
              quickRun({
                tool: 'create_folder',
                description: `Create folder '${folderName}' on Desktop`,
                permission: 'CONTROL',
                params: { name: folderName.trim(), location: 'desktop' },
              });
              setFolderName('');
            }}
          >
            <FolderPlus size={14} /> Create
          </button>
        </div>
      </div>

      <div className="card">
        <div className="card-title">
          <span>Admin actions (always require approval)</span>
          <span className="badge badge-admin">ADMIN</span>
        </div>
        <div className="row" style={{ flexWrap: 'wrap' }}>
          <button
            className="btn"
            onClick={() =>
              quickRun({
                tool: 'organize_desktop',
                description: 'Organize loose Desktop files into category folders',
                permission: 'ADMIN',
                requiresConfirmation: true,
              })
            }
          >
            Organize Desktop
          </button>
          <button
            className="btn"
            onClick={() =>
              quickRun({
                tool: 'lock_screen',
                description: 'Lock the Windows workstation',
                permission: 'ADMIN',
                requiresConfirmation: true,
              })
            }
          >
            Lock screen
          </button>
        </div>
      </div>

      {/* System Health & Self-Healing */}
      </>
      )}
      <div className="card">
        <div className="card-title">
          <span className="row">
            <HeartPulse size={15} /> Self-healing & diagnostics
          </span>
          <div className="row">
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={handleRecoverDb}>
              <Wrench size={12} /> Reconnect DB
            </button>
            <button className="btn" style={{ padding: '4px 10px', fontSize: 12 }} onClick={handleAnalyze}>
              Analyze errors
            </button>
          </div>
        </div>

        {health && (
          <div className="grid-3" style={{ marginBottom: 12 }}>
            {Object.entries(health.components || {}).map(([name, info]) => (
              <div key={name} className="list-item">
                <span style={{ textTransform: 'capitalize', fontWeight: 500 }}>{name.replace('_', ' ')}</span>
                <span className={info.status === 'ok' ? 'badge badge-control' : info.status === 'warning' ? 'badge badge-warn' : 'badge badge-muted'}>
                  {info.status}
                </span>
              </div>
            ))}
          </div>
        )}

        {health?.gitCheckpoint && (
          <div className="muted" style={{ marginBottom: 10 }}>
            Git checkpoint: <strong>{health.gitCheckpoint.branch}</strong> @ <code>{health.gitCheckpoint.commit}</code> ({health.gitCheckpoint.clean ? 'clean' : 'uncommitted changes'})
          </div>
        )}

        {analysis && (
          <div className="list-item" style={{ flexDirection: 'column', alignItems: 'flex-start', marginBottom: 12 }}>
            <strong>Diagnostic report ({analysis.analyzedIncidents} incidents, {analysis.analyzedErrorLogs} warning/error logs)</strong>
            <ul style={{ paddingLeft: 18, fontSize: 12, color: 'var(--text-muted)' }}>
              {(analysis.suggestions || []).map((s, i) => (
                <li key={i}>{s}</li>
              ))}
            </ul>
            <span className="muted">{analysis.note}</span>
          </div>
        )}

        <div className="muted" style={{ marginBottom: 6 }}>Recent incidents</div>
        <div className="table-list" style={{ maxHeight: 180, overflowY: 'auto' }}>
          {incidents.length === 0 ? (
            <div className="muted">No incidents recorded.</div>
          ) : (
            incidents.map((inc) => (
              <div key={inc.id} className="list-item">
                <div>
                  <div style={{ fontWeight: 500, fontSize: 13 }}>{inc.component}: {inc.message}</div>
                  <div className="muted">{inc.recovery_action || 'logged'}</div>
                </div>
                <span className={inc.recovered ? 'badge badge-control' : 'badge badge-warn'}>
                  {inc.recovered ? 'recovered' : inc.severity}
                </span>
              </div>
            ))
          )}
        </div>
      </div>

      {/* Capability Manifest (Module A5) */}
      <div className="card" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
        <div className="card-title" style={{ marginBottom: 0 }}>
          <span>Capability Manifest ({capabilities.length})</span>
          <select className="select" style={{ width: 'auto' }} value={capLevel} onChange={(e) => setCapLevel(e.target.value)}>
            <option value="ALL">All levels</option>
            <option value="READ">READ</option>
            <option value="CONTROL">CONTROL</option>
            <option value="SYSTEM">SYSTEM</option>
            <option value="ADMIN">ADMIN</option>
          </select>
        </div>
        <input className="input" value={capSearch} onChange={(e) => setCapSearch(e.target.value)} placeholder="Search capabilities (e.g. ping, service, window)…" />
        <div className="table-list" style={{ maxHeight: 220, overflowY: 'auto' }}>
          {capabilities
            .filter((c) => (capLevel === 'ALL' || c.level === capLevel) && (!capSearch.trim() || c.name.toLowerCase().includes(capSearch.toLowerCase()) || c.description.toLowerCase().includes(capSearch.toLowerCase())))
            .map((c) => (
              <div key={c.name} className="list-item">
                <div>
                  <div style={{ fontWeight: 500 }}>{c.name} {c.dry_run ? <span className="muted">(dry-run)</span> : null}</div>
                  <div className="muted">{c.description}</div>
                </div>
                <span className={c.level === 'ADMIN' ? 'badge badge-admin' : c.level === 'SYSTEM' ? 'badge badge-warn' : c.level === 'CONTROL' ? 'badge badge-control' : 'badge badge-read'}>
                  {c.level}
                </span>
              </div>
            ))}
        </div>
      </div>

      {/* Audit Log */}
      <div className="card">
        <div className="card-title">Audit log</div>
        <div className="table-list" style={{ maxHeight: 180, overflowY: 'auto' }}>
          {auditLogs.length === 0 ? (
            <div className="muted">No device-control actions logged yet.</div>
          ) : (
            auditLogs.slice(0, 20).map((a) => (
              <div key={a.id} className="list-item">
                <div>
                  <span style={{ fontWeight: 500 }}>{a.tool}</span>
                  <span className="muted"> • {a.permission}</span>
                </div>
                <span className={a.status === 'completed' ? 'badge badge-control' : 'badge badge-warn'}>
                  {a.status}
                </span>
              </div>
            ))
          )}
        </div>
      </div>
    </div>
  );
}
