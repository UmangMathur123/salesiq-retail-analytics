import React, { useEffect, useState } from "react";
import { apiFetch, UserRole } from "../api";

interface ConnectorCap {
  source_type: string;
  display_name: string;
  group: string;
  supports_incremental: boolean;
  supports_live: boolean;
  description: string;
}

interface ConnectionItem {
  connection_id: string;
  name: string;
  connector_type: string;
  group_name: string;
  status: string;
  schedule_mode: string;
  last_sync_at: string | null;
  next_run_at: string | null;
  row_count: number;
  consecutive_failures: number;
}

interface Props {
  role: UserRole;
  onDataReady: () => void;
}

const CANONICAL_FIELDS = [
  { key: "date", label: "Date (required)", required: true },
  { key: "item_id", label: "Product / SKU ID (required)", required: true },
  { key: "units", label: "Units Sold (required)", required: true },
  { key: "store_id", label: "Store / Branch ID", required: false },
  { key: "item_name", label: "Product Name", required: false },
  { key: "category", label: "Category", required: false },
  { key: "price", label: "Unit Price", required: false },
  { key: "revenue", label: "Revenue", required: false },
  { key: "cost", label: "Unit Cost (optional)", required: false },
  { key: "stock_on_hand", label: "Stock On Hand (optional)", required: false },
  { key: "open_orders", label: "Open Orders (optional)", required: false },
  { key: "lead_time_days", label: "Lead Time Days (optional)", required: false },
  { key: "promotion", label: "Promotion / Event (optional)", required: false },
];

export const DataConnectionsView: React.FC<Props> = ({ role, onDataReady }) => {
  const canEdit = role === "Analyst" || role === "Admin";

  const [loading, setLoading] = useState(true);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [workspaceInfo, setWorkspaceInfo] = useState<any>(null);
  const [connections, setConnections] = useState<ConnectionItem[]>([]);
  const [catalog, setCatalog] = useState<ConnectorCap[]>([]);
  const [presets, setPresets] = useState<Record<string, any>>({});
  const [datasets, setDatasets] = useState<any[]>([]);
  const [apiKeys, setApiKeys] = useState<any[]>([]);
  const [newApiKeyPlain, setNewApiKeyPlain] = useState<string | null>(null);

  // Wizard / Modal state
  const [showAddModal, setShowAddModal] = useState(false);
  const [wizardStep, setWizardStep] = useState<"source" | "connect" | "map" | "quality" | "forecast">("source");
  const [selectedSource, setSelectedSource] = useState<string>("file_upload");
  const [busy, setBusy] = useState(false);

  // File upload / mapping state
  const [uploadMeta, setUploadMeta] = useState<any>(null);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [templateName, setTemplateName] = useState("Default Business Mapping");
  const [dateFormat, setDateFormat] = useState("");
  const [wideFormat, setWideFormat] = useState(false);
  const [qualityReport, setQualityReport] = useState<any>(null);
  const [forecastHorizon, setForecastHorizon] = useState(28);

  // DB / App connection form state
  const [connName, setConnName] = useState("");
  const [dbHost, setDbHost] = useState("");
  const [dbPort, setDbPort] = useState("5432");
  const [dbName, setDbName] = useState("");
  const [dbUser, setDbUser] = useState("");
  const [dbPass, setDbPass] = useState("");
  const [dbSsl, setDbSsl] = useState("prefer");
  const [dbTable, setDbTable] = useState("");
  const [dbSql, setDbSql] = useState("");
  const [sshEnabled, setSshEnabled] = useState(false);
  const [sshHost, setSshHost] = useState("");
  const [scheduleMode, setScheduleMode] = useState<"manual" | "hourly" | "daily">("daily");
  const [appToken, setAppToken] = useState("");
  const [appUrlOrId, setAppUrlOrId] = useState("");
  const [appSecondarySecret, setAppSecondarySecret] = useState("");
  const [gsAuthMode, setGsAuthMode] = useState<"public_link" | "oauth">("public_link");
  const [activeConnectionId, setActiveConnectionId] = useState<string | null>(null);
  const [testWarnings, setTestWarnings] = useState<string[]>([]);

  // Sync history state
  const [historyConn, setHistoryConn] = useState<ConnectionItem | null>(null);
  const [runs, setRuns] = useState<any[]>([]);

  async function refreshAll() {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [ws, conns, cat, pres, ds] = await Promise.all([
        apiFetch("/workspaces/current"),
        apiFetch<{ items: ConnectionItem[] }>("/connections"),
        apiFetch<{ connectors: ConnectorCap[] }>("/connections/catalog"),
        apiFetch<{ presets: Record<string, any> }>("/connections/templates/presets"),
        apiFetch<{ items: any[] }>("/datasets"),
      ]);
      setWorkspaceInfo(ws);
      setConnections(conns.items || []);
      setCatalog(cat.connectors || []);
      setPresets(pres.presets || {});
      setDatasets(ds.items || []);
      if (canEdit) {
        const keys = await apiFetch<{ items: any[] }>("/api-keys");
        setApiKeys(keys.items || []);
      }
    } catch (e: any) {
      setErrorMsg(e.message || "Could not load data connections.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    refreshAll();
  }, []);

  function openAddWizard() {
    setErrorMsg(null);
    setSuccessMsg(null);
    setTestWarnings([]);
    setUploadMeta(null);
    setQualityReport(null);
    setActiveConnectionId(null);
    setConnName("");
    setAppUrlOrId("");
    setAppToken("");
    setGsAuthMode("public_link");
    setWizardStep("source");
    setShowAddModal(true);
  }

  async function handleLoadSampleM5() {
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await apiFetch<any>("/workspaces/sample-m5", { method: "POST" });
      setSuccessMsg(`Sample M5 dataset loaded (${res.series_count} series, ${res.daily_rows} rows) and first forecast is ready.`);
      setShowAddModal(false);
      await refreshAll();
      onDataReady();
    } catch (e: any) {
      setErrorMsg(e.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleFileSelect(e: React.ChangeEvent<HTMLInputElement>) {
    const file = e.target.files?.[0];
    if (!file) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const form = new FormData();
      form.append("file", file);
      const token = localStorage.getItem("ssip_token");
      const csrf = localStorage.getItem("ssip_csrf");
      const headers: Record<string, string> = {};
      if (token) headers["Authorization"] = `Bearer ${token}`;
      if (csrf) headers["X-CSRF-Token"] = csrf;
      const resp = await fetch("/api/v1/uploads", {
        method: "POST",
        headers,
        body: form,
        credentials: "include",
      });
      if (!resp.ok) {
        const body = await resp.json().catch(() => ({}));
        throw new Error(body.message || "Upload failed. Check file format and size.");
      }
      const data = await resp.json();
      setUploadMeta(data);
      setActiveConnectionId(data.connection_id);
      setMapping(data.suggested_mapping || {});
      setDateFormat(data.detected_date_format || "");
      setWideFormat(Boolean(data.is_wide_format));
      setTemplateName(`${data.filename} mapping`);
      setWizardStep("map");
    } catch (err: any) {
      setErrorMsg(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveRemoteConnection(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setErrorMsg(null);
    setTestWarnings([]);
    try {
      let config: Record<string, any> = {};
      let credentials: Record<string, any> = {};
      if (selectedSource === "postgres" || selectedSource === "mysql" || selectedSource === "mssql") {
        config = {
          host: dbHost,
          port: parseInt(dbPort, 10) || 5432,
          database: dbName,
          ssl_mode: dbSsl,
          table_name: dbTable || undefined,
          sql_query: dbSql || undefined,
          ssh_tunnel: sshEnabled ? { enabled: true, host: sshHost } : { enabled: false },
        };
        credentials = { username: dbUser, password: dbPass };
      } else if (selectedSource === "google_sheets") {
        const trimmedLink = appUrlOrId.trim();
        config = {
          spreadsheet_url: trimmedLink,
          spreadsheet_id: trimmedLink,
          auth_mode: gsAuthMode,
          ...(gsAuthMode === "oauth" && dbTable.trim() ? { sheet_range: dbTable.trim() } : {}),
        };
        credentials =
          gsAuthMode === "oauth"
            ? { access_token: appToken, scope: "https://www.googleapis.com/auth/spreadsheets.readonly" }
            : {};
      } else if (selectedSource === "shopify") {
        config = { shop_domain: appUrlOrId };
        credentials = { access_token: appToken };
      } else if (selectedSource === "woocommerce") {
        config = { store_url: appUrlOrId };
        credentials = { consumer_key: appToken, consumer_secret: appSecondarySecret };
      } else if (selectedSource === "tally_export") {
        config = { agent_mode: true };
      }

      const payload = {
        name: connName.trim() || (selectedSource === "google_sheets" ? "Google Sheet" : `${selectedSource} connection`),
        connector_type: selectedSource,
        config,
        credentials,
        schedule_mode: scheduleMode,
      };
      const saved = activeConnectionId
        ? await apiFetch<ConnectionItem>(`/connections/${activeConnectionId}`, {
            method: "PATCH",
            body: JSON.stringify(payload),
          })
        : await apiFetch<ConnectionItem>("/connections", {
            method: "POST",
            body: JSON.stringify(payload),
          });
      setActiveConnectionId(saved.connection_id);

      const testRes = await apiFetch<any>(`/connections/${saved.connection_id}/test`, { method: "POST" });
      if (!testRes.ok) {
        setErrorMsg(testRes.message || "Connection test failed.");
        return;
      }
      setTestWarnings(testRes.warnings || []);

      if (selectedSource === "rest_ingest" || selectedSource === "webhook_push" || selectedSource === "tally_export") {
        setSuccessMsg("Live feed connection created. Use your API key or webhook signature to push records.");
        setShowAddModal(false);
        await refreshAll();
        return;
      }

      const schemaRes = await apiFetch<any>(`/connections/${saved.connection_id}/schema`);
      setUploadMeta({
        columns: schemaRes.entities?.[0]?.columns?.map((c: any) => c.name) || Object.values(schemaRes.suggested_mapping || {}),
        preview: schemaRes.sample_rows || [],
        entities: schemaRes.entities || [],
      });
      setMapping(schemaRes.suggested_mapping || {});
      setWizardStep("map");
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    } finally {
      setBusy(false);
    }
  }

  function applyErpPreset(presetKey: string) {
    const p = presets[presetKey];
    if (!p) return;
    setMapping(p.mapping || {});
    setDateFormat(p.date_format || "");
    setWideFormat(Boolean(p.wide_format));
    setTemplateName(p.name || presetKey);
  }

  async function handleRunQualityCheck() {
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await apiFetch<any>("/mappings", {
        method: "PUT",
        body: JSON.stringify({
          connection_id: activeConnectionId,
          upload_id: uploadMeta?.upload_id || null,
          template_name: templateName,
          connector_type: selectedSource,
          mapping,
          date_format: dateFormat || null,
          wide_format: wideFormat,
          save_as_template: true,
          import_now: false,
        }),
      });
      setQualityReport(res.quality_report);
      setWizardStep("quality");
    } catch (err: any) {
      setErrorMsg(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleImportAndForecast(runForecast: boolean) {
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await apiFetch<any>("/mappings", {
        method: "PUT",
        body: JSON.stringify({
          connection_id: activeConnectionId,
          upload_id: uploadMeta?.upload_id || null,
          template_name: templateName,
          connector_type: selectedSource,
          mapping,
          date_format: dateFormat || null,
          wide_format: wideFormat,
          save_as_template: true,
          import_now: true,
          run_forecast: runForecast,
          horizon: forecastHorizon,
        }),
      });
      setSuccessMsg(
        `Imported dataset v${res.version_num} (${res.row_count} rows, verdict: ${res.verdict}).` +
          (runForecast ? " First forecast is now live!" : "")
      );
      setShowAddModal(false);
      await refreshAll();
      if (runForecast) onDataReady();
    } catch (err: any) {
      setErrorMsg(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleSyncNow(conn: ConnectionItem) {
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await apiFetch<any>(`/connections/${conn.connection_id}/sync`, { method: "POST" });
      setSuccessMsg(`Synced '${conn.name}': ${res.rows_added} added, ${res.rows_updated} updated.`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    } finally {
      setBusy(false);
    }
  }

  async function handleViewRuns(conn: ConnectionItem) {
    setHistoryConn(conn);
    try {
      const res = await apiFetch<{ items: any[] }>(`/connections/${conn.connection_id}/runs`);
      setRuns(res.items || []);
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  }

  async function handleDeleteConnection(conn: ConnectionItem) {
    try {
      await apiFetch(`/connections/${conn.connection_id}`, { method: "DELETE" });
      setSuccessMsg(`Deleted connection '${conn.name}'.`);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  }

  async function handleCreateApiKey() {
    try {
      const res = await apiFetch<any>("/api-keys", {
        method: "POST",
        body: JSON.stringify({ name: "POS / Tally Agent Key" }),
      });
      setNewApiKeyPlain(res.api_key);
      await refreshAll();
    } catch (err: any) {
      setErrorMsg(err.message);
    }
  }

  const groups = ["Files", "Databases", "Business software", "Online stores", "API and live feeds"];

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 20 }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">Data Connections</h1>
          <p className="page-subtitle">
            Workspace: <strong>{workspaceInfo?.name || "Default"}</strong> · Data fresh as of:{" "}
            <span className="font-mono">
              {workspaceInfo?.data_fresh_as_of
                ? new Date(workspaceInfo.data_fresh_as_of).toLocaleString()
                : "No custom sync yet"}
            </span>{" "}
            · Forecasts are batch-updated after each sync (not per-second real-time).
          </p>
        </div>
        {canEdit && (
          <div style={{ display: "flex", gap: 8 }}>
            <button className="btn btn-secondary" onClick={handleLoadSampleM5} disabled={busy}>
              <span className="material-symbols-outlined">science</span>
              <span>Try sample M5 data</span>
            </button>
            <button className="btn" onClick={openAddWizard}>
              <span className="material-symbols-outlined">add</span>
              <span>Add connection</span>
            </button>
          </div>
        )}
      </div>

      {errorMsg && (
        <div className="alert-banner alert-error" role="alert">
          {errorMsg}
        </div>
      )}
      {successMsg && (
        <div className="alert-banner alert-info" role="status">
          {successMsg}
        </div>
      )}

      <div className="card">
        <h3>Data Connections</h3>
        {loading ? (
          <p>Loading connections...</p>
        ) : connections.length === 0 ? (
          <div style={{ padding: "18px 0" }}>
            <p><strong>Connect your first data source</strong> — upload CSV/Excel sales exports, connect a read-only database, or try the M5 sample dataset.</p>
            {canEdit && (
              <button className="btn" onClick={openAddWizard}>
                Connect First Source
              </button>
            )}
          </div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Name</th>
                <th>Source</th>
                <th>Status</th>
                <th>Schedule</th>
                <th>Last Sync</th>
                <th>Rows</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {connections.map((c) => (
                <tr key={c.connection_id}>
                  <td>{c.name}</td>
                  <td>{c.connector_type}</td>
                  <td>
                    <span className={`badge ${c.status === "error" ? "badge-high" : c.status === "connected" ? "badge-low" : "badge-medium"}`}>
                      {c.status.toUpperCase()}
                    </span>
                  </td>
                  <td>{c.schedule_mode}</td>
                  <td>{c.last_sync_at ? new Date(c.last_sync_at).toLocaleString() : "Never"}</td>
                  <td>{c.row_count}</td>
                  <td style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                    {canEdit && (
                      <button className="btn btn-secondary" onClick={() => handleSyncNow(c)} disabled={busy}>
                        Sync
                      </button>
                    )}
                    <button className="btn btn-secondary" onClick={() => handleViewRuns(c)}>
                      History
                    </button>
                    {canEdit && (
                      <button className="btn btn-secondary" onClick={() => handleDeleteConnection(c)}>
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>

      {historyConn && (
        <div className="card">
          <div className="topbar" style={{ marginBottom: 8 }}>
            <h3 style={{ margin: 0 }}>Sync History — {historyConn.name}</h3>
            <button className="btn btn-secondary" onClick={() => setHistoryConn(null)}>Close</button>
          </div>
          {runs.length === 0 ? (
            <p>No sync runs recorded yet.</p>
          ) : (
            <table>
              <thead>
                <tr><th>Started</th><th>Status</th><th>Added</th><th>Updated</th><th>Errors</th><th>Action</th></tr>
              </thead>
              <tbody>
                {runs.map((r) => (
                  <tr key={r.run_id}>
                    <td>{new Date(r.started_at).toLocaleString()}</td>
                    <td><span className={`badge ${r.status === "succeeded" ? "badge-low" : "badge-high"}`}>{r.status.toUpperCase()}</span></td>
                    <td>{r.rows_added}</td>
                    <td>{r.rows_updated}</td>
                    <td>{r.errors?.length ? r.errors[0].error : "None"}</td>
                    <td>
                      {canEdit && r.status !== "succeeded" && (
                        <button className="btn btn-secondary" onClick={() => handleSyncNow(historyConn)}>Retry</button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <h3>Versioned Datasets</h3>
          {datasets.length === 0 ? (
            <p className="kpi-label">No imported dataset versions yet.</p>
          ) : (
            <table>
              <thead><tr><th>Version</th><th>Rows</th><th>Series</th><th>Range</th><th>Verdict</th></tr></thead>
              <tbody>
                {datasets.map((d) => (
                  <tr key={d.dataset_id}>
                    <td>v{d.version_num} {d.is_active ? "(Active)" : ""}</td>
                    <td>{d.row_count}</td>
                    <td>{d.series_count}</td>
                    <td>{d.date_min} → {d.date_max}</td>
                    <td>
                      <span className={`badge ${d.verdict === "Ready" ? "badge-low" : d.verdict === "Not enough data" ? "badge-high" : "badge-medium"}`}>
                        {d.verdict}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        {canEdit && (
          <div className="card">
            <div className="topbar" style={{ marginBottom: 8 }}>
              <h3 style={{ margin: 0 }}>Ingestion API Keys (POS / Tally Agent)</h3>
              <button className="btn btn-secondary" onClick={handleCreateApiKey}>Generate API Key</button>
            </div>
            {newApiKeyPlain && (
              <div className="alert-banner alert-warn">
                Copy this API key now (shown once): <code>{newApiKeyPlain}</code>
              </div>
            )}
            <table>
              <thead><tr><th>Name</th><th>Prefix</th><th>Status</th></tr></thead>
              <tbody>
                {apiKeys.map((k) => (
                  <tr key={k.key_id}>
                    <td>{k.name}</td>
                    <td><code>{k.key_prefix}...</code></td>
                    <td>{k.active ? "Active" : "Revoked"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {showAddModal && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Add data connection wizard">
          <div className="card modal-panel">
            <div className="topbar">
              <h2 style={{ margin: 0 }}>Add Data Connection — Step: {wizardStep.toUpperCase()}</h2>
              <button className="btn btn-secondary" onClick={() => setShowAddModal(false)}>Close</button>
            </div>

            {wizardStep === "source" && (
              <div>
                {groups.map((grp) => {
                  const cards = catalog.filter((c) => c.group === grp);
                  if (!cards.length) return null;
                  return (
                    <div key={grp} style={{ marginBottom: 14 }}>
                      <h4 style={{ marginBottom: 6 }}>{grp}</h4>
                      <div className="grid-4">
                        {cards.map((c) => (
                          <button
                            key={c.source_type}
                            className="card source-card"
                            onClick={() => {
                              setSelectedSource(c.source_type);
                              setActiveConnectionId(null);
                              setErrorMsg(null);
                              if (c.source_type === "google_sheets") {
                                setGsAuthMode("public_link");
                              }
                              setDbPort(c.source_type === "mysql" ? "3306" : c.source_type === "mssql" ? "1433" : "5432");
                              setWizardStep("connect");
                            }}
                          >
                            <strong>{c.display_name}</strong>
                            <div className="kpi-label" style={{ marginTop: 4 }}>{c.description}</div>
                          </button>
                        ))}
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {wizardStep === "connect" && (
              <div>
                {selectedSource === "file_upload" || selectedSource === "tally_export" ? (
                  <div>
                    <p>
                      Upload a <strong>.csv</strong>, <strong>.xlsx</strong>, or <strong>Tally .xml</strong> sales export (max 25 MB).
                    </p>
                    <input type="file" accept=".csv,.xlsx,.xml" onChange={handleFileSelect} disabled={busy} />
                    <div className="toolbar" style={{ marginTop: 12 }}>
                      <span className="kpi-label">ERP Mapping Presets:</span>
                      {Object.keys(presets).map((k) => (
                        <button key={k} className="btn btn-secondary" type="button" onClick={() => applyErpPreset(k)}>
                          {k.toUpperCase()}
                        </button>
                      ))}
                    </div>
                  </div>
                ) : (
                  <form onSubmit={handleSaveRemoteConnection} style={{ display: "grid", gap: 10 }}>
                    {selectedSource === "google_sheets" && gsAuthMode === "public_link" ? (
                      <div className="alert-banner alert-info">
                        Paste your Google Sheet link below. Make sure the sheet is shared as{" "}
                        <strong>Anyone with the link → Viewer</strong> (or <strong>Published to web</strong>).
                      </div>
                    ) : (
                      <div className="alert-banner alert-info">
                        Use a dedicated <strong>READ-ONLY</strong> database user or read-only API token. Credentials are encrypted and never sent back to the browser.
                      </div>
                    )}
                    <label>
                      Connection Name{" "}
                      <input
                        className="input"
                        placeholder={selectedSource === "google_sheets" ? "Google Sheet (optional)" : "Connection name"}
                        value={connName}
                        onChange={(e) => setConnName(e.target.value)}
                        required={selectedSource !== "google_sheets"}
                      />
                    </label>
                    {(selectedSource === "postgres" || selectedSource === "mysql" || selectedSource === "mssql") && (
                      <>
                        <div className="toolbar">
                          <label>Host <input className="input" value={dbHost} onChange={(e) => setDbHost(e.target.value)} required /></label>
                          <label>Port <input className="input" value={dbPort} onChange={(e) => setDbPort(e.target.value)} required /></label>
                          <label>Database <input className="input" value={dbName} onChange={(e) => setDbName(e.target.value)} required /></label>
                          <label>SSL <select className="select" value={dbSsl} onChange={(e) => setDbSsl(e.target.value)}><option value="prefer">Prefer</option><option value="require">Require</option><option value="disable">Disable</option></select></label>
                        </div>
                        <div className="toolbar">
                          <label>Read-only Username <input className="input" value={dbUser} onChange={(e) => setDbUser(e.target.value)} required /></label>
                          <label>Password <input className="input" type="password" value={dbPass} onChange={(e) => setDbPass(e.target.value)} required /></label>
                        </div>
                        <label>Table / View Name <input className="input" placeholder="e.g. daily_orders" value={dbTable} onChange={(e) => setDbTable(e.target.value)} /></label>
                        <label>Or Single SELECT Query <input className="input" placeholder="SELECT order_date, sku, qty FROM orders" value={dbSql} onChange={(e) => setDbSql(e.target.value)} /></label>
                        <label><input type="checkbox" checked={sshEnabled} onChange={(e) => setSshEnabled(e.target.checked)} /> Use SSH Tunnel</label>
                        {sshEnabled && <input className="input" placeholder="SSH Bastion Host" value={sshHost} onChange={(e) => setSshHost(e.target.value)} />}
                      </>
                    )}
                    {selectedSource === "google_sheets" && (
                      <>
                        <div className="toolbar" style={{ gap: 8 }}>
                          <button
                            type="button"
                            className={`btn btn-sm ${gsAuthMode === "public_link" ? "btn-primary" : "btn-secondary"}`}
                            onClick={() => setGsAuthMode("public_link")}
                          >
                            Just Paste Sheet Link (No Token)
                          </button>
                          <button
                            type="button"
                            className={`btn btn-sm ${gsAuthMode === "oauth" ? "btn-primary" : "btn-secondary"}`}
                            onClick={() => setGsAuthMode("oauth")}
                          >
                            Private Sheet (OAuth Token)
                          </button>
                        </div>
                        <label>
                          Google Sheet Link (or Spreadsheet ID)
                          <input
                            className="input"
                            placeholder="https://docs.google.com/spreadsheets/d/.../edit#gid=0"
                            value={appUrlOrId}
                            onChange={(e) => setAppUrlOrId(e.target.value)}
                            required
                          />
                        </label>
                        {gsAuthMode === "oauth" && (
                          <>
                            <label>
                              Read-Only OAuth Token
                              <input className="input" type="password" value={appToken} onChange={(e) => setAppToken(e.target.value)} required />
                            </label>
                            <label>
                              Sheet Tab / Range (optional)
                              <input className="input" placeholder="Sheet1!A1:Z50000" value={dbTable} onChange={(e) => setDbTable(e.target.value)} />
                            </label>
                          </>
                        )}
                      </>
                    )}
                    {(selectedSource === "shopify" || selectedSource === "woocommerce") && (
                      <>
                        <label>
                          {selectedSource === "shopify" ? "Shop Domain (myshop.myshopify.com)" : "Store URL (https://...)"}
                          <input className="input" value={appUrlOrId} onChange={(e) => setAppUrlOrId(e.target.value)} required />
                        </label>
                        <label>
                          {selectedSource === "woocommerce" ? "Consumer Key (Read-Only)" : "Read-Only OAuth / Admin Token"}
                          <input className="input" type="password" value={appToken} onChange={(e) => setAppToken(e.target.value)} required />
                        </label>
                        {selectedSource === "woocommerce" && (
                          <label>Consumer Secret <input className="input" type="password" value={appSecondarySecret} onChange={(e) => setAppSecondarySecret(e.target.value)} required /></label>
                        )}
                      </>
                    )}
                    <label>
                      Sync Schedule{" "}
                      <select className="select" value={scheduleMode} onChange={(e) => setScheduleMode(e.target.value as any)}>
                        <option value="manual">Manual</option>
                        <option value="hourly">Hourly (Prefect)</option>
                        <option value="daily">Daily (Prefect)</option>
                      </select>
                    </label>
                    <button className="btn" type="submit" disabled={busy}>{busy ? "Testing..." : "Test & Inspect Schema"}</button>
                  </form>
                )}
              </div>
            )}

            {wizardStep === "map" && uploadMeta && (
              <div>
                {testWarnings.length > 0 && <div className="alert-banner alert-warn">{testWarnings.join(" ")}</div>}
                <div className="toolbar">
                  <label>Template Name <input className="input" value={templateName} onChange={(e) => setTemplateName(e.target.value)} /></label>
                  <label>Date Format <input className="input" placeholder="auto (%Y-%m-%d)" value={dateFormat} onChange={(e) => setDateFormat(e.target.value)} /></label>
                  <label><input type="checkbox" checked={wideFormat} onChange={(e) => setWideFormat(e.target.checked)} /> Wide format (date columns)</label>
                </div>
                <div className="grid-2">
                  <div>
                    <h4>Map Columns to SalesIQ Canonical Schema</h4>
                    {CANONICAL_FIELDS.map((cf) => (
                      <div key={cf.key} style={{ display: "flex", justifyContent: "space-between", marginBottom: 6, gap: 8 }}>
                        <span>{cf.label}</span>
                        <select
                          className="select"
                          value={mapping[cf.key] || ""}
                          onChange={(e) => setMapping({ ...mapping, [cf.key]: e.target.value })}
                        >
                          <option value="">-- Not mapped --</option>
                          {(uploadMeta.columns || []).map((col: string) => (
                            <option key={col} value={col}>{col}</option>
                          ))}
                        </select>
                      </div>
                    ))}
                  </div>
                  <div>
                    <h4>Preview (First 20 Rows)</h4>
                    <div style={{ maxHeight: 340, overflow: "auto" }}>
                      <table>
                        <thead>
                          <tr>{(uploadMeta.columns || []).slice(0, 6).map((c: string) => <th key={c}>{c}</th>)}</tr>
                        </thead>
                        <tbody>
                          {(uploadMeta.preview || []).slice(0, 10).map((row: any, i: number) => (
                            <tr key={i}>
                              {(uploadMeta.columns || []).slice(0, 6).map((c: string) => <td key={c}>{String(row[c] ?? "")}</td>)}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                </div>
                <div style={{ marginTop: 14, display: "flex", gap: 8 }}>
                  <button className="btn" onClick={handleRunQualityCheck} disabled={busy}>Run Data-Quality Check</button>
                </div>
              </div>
            )}

            {wizardStep === "quality" && qualityReport && (
              <div>
                <div className={`alert-banner ${qualityReport.verdict === "Ready" ? "alert-info" : qualityReport.verdict === "Not enough data" ? "alert-error" : "alert-warn"}`}>
                  <strong>Verdict: {qualityReport.verdict}</strong> · {qualityReport.minimum_history_rule}
                </div>
                <div className="grid-4">
                  <div className="card"><div className="kpi-label">Rows</div><div className="kpi-value">{qualityReport.row_count}</div></div>
                  <div className="card"><div className="kpi-label">Series</div><div className="kpi-value">{qualityReport.series_count}</div></div>
                  <div className="card"><div className="kpi-label">Duplicates / Negatives</div><div className="kpi-value">{qualityReport.duplicate_rows} / {qualityReport.negative_units}</div></div>
                  <div className="card"><div className="kpi-label">Date Gaps</div><div className="kpi-value">{qualityReport.date_gaps}</div></div>
                </div>
                {qualityReport.warnings?.length > 0 && (
                  <ul>{qualityReport.warnings.map((w: string, idx: number) => <li key={idx}>{w}</li>)}</ul>
                )}
                {qualityReport.errors?.length > 0 && (
                  <ul>{qualityReport.errors.map((err: string, idx: number) => <li key={idx} style={{ color: "#b91c1c" }}>{err}</li>)}</ul>
                )}
                <div className="toolbar" style={{ marginTop: 14 }}>
                  <label>
                    Forecast Horizon (days){" "}
                    <select className="select" value={forecastHorizon} onChange={(e) => setForecastHorizon(Number(e.target.value))}>
                      <option value={14}>14 days</option>
                      <option value={28}>28 days</option>
                      <option value={56}>56 days</option>
                    </select>
                  </label>
                  <button className="btn" onClick={() => handleImportAndForecast(true)} disabled={busy || qualityReport.verdict === "Not enough data"}>
                    {busy ? "Importing & Forecasting..." : "Import & Generate First Forecast"}
                  </button>
                  <button className="btn btn-secondary" onClick={() => handleImportAndForecast(false)} disabled={busy || qualityReport.verdict === "Not enough data"}>
                    Import Data Only
                  </button>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
};
