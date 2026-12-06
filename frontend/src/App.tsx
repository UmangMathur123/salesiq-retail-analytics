import React, { useEffect, useMemo, useState } from "react";
import { apiFetch, downloadCsv, User } from "./api";
import { DataConnectionsView } from "./components/DataConnectionsView";
import { ForecastChart } from "./components/ForecastChart";
import { SalesTrendChart } from "./components/SalesTrendChart";

type Screen =
  | "overview"
  | "data"
  | "forecast"
  | "whatif"
  | "inventory"
  | "alerts"
  | "assistant"
  | "models"
  | "users";

interface Catalog {
  stores: { store_id: string; state_id: string }[];
  categories: string[];
  departments: string[];
  items: { item_id: string; dept_id: string; cat_id: string; demand_class: string }[];
}

const SalesIQLogo = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" aria-hidden="true">
    <path d="M3 17l6-6 4 4 8-8" strokeLinecap="round" strokeLinejoin="round" />
    <path d="M17 7h4v4" strokeLinecap="round" strokeLinejoin="round" />
  </svg>
);

export default function App() {
  const [user, setUser] = useState<User | null>(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [screen, setScreen] = useState<Screen>("overview");
  const [darkMode, setDarkMode] = useState<boolean>(() => localStorage.getItem("salesiq_theme") === "dark");
  const [sidebarOpen, setSidebarOpen] = useState(false);

  // Login form state
  const [email, setEmail] = useState("analyst@ssip.example.com");
  const [password, setPassword] = useState("AnalystPass123!");
  const [showPassword, setShowPassword] = useState(false);
  const [loginError, setLoginError] = useState<string | null>(null);
  const [loginBusy, setLoginBusy] = useState(false);

  // Shared catalog + filters
  const [catalog, setCatalog] = useState<Catalog | null>(null);
  const [selectedStore, setSelectedStore] = useState("CA_1");
  const [selectedCategory, setSelectedCategory] = useState("");
  const [selectedItem, setSelectedItem] = useState("FOODS_1_001");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [globalError, setGlobalError] = useState<string | null>(null);

  // Screen states
  const [summary, setSummary] = useState<any>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);

  const [fcLevel, setFcLevel] = useState("item");
  const [forecasts, setForecasts] = useState<any>(null);
  const [explanations, setExplanations] = useState<any>(null);
  const [fcLoading, setFcLoading] = useState(false);

  // What-if slider & state
  const [basePriceEst, setBasePriceEst] = useState<number>(2.8);
  const [priceRange, setPriceRange] = useState<{ min: number; max: number } | null>(null);
  const [pricePctDelta, setPricePctDelta] = useState<number>(0);
  const [plannedPrice, setPlannedPrice] = useState("2.80");
  const [whatifResult, setWhatifResult] = useState<any>(null);
  const [whatifBusy, setWhatifBusy] = useState(false);

  // Inventory
  const [recs, setRecs] = useState<any[]>([]);
  const [invSearch, setInvSearch] = useState("");
  const [invLeadTime, setInvLeadTime] = useState("3");
  const [invServiceLevel, setInvServiceLevel] = useState("0.95");
  const [invOnHand, setInvOnHand] = useState("20");
  const [simResult, setSimResult] = useState<any>(null);
  const [invBusy, setInvBusy] = useState(false);

  // Alerts
  const [alerts, setAlerts] = useState<any[]>([]);
  const [alertFilter, setAlertFilter] = useState<string>("all");
  const [alertsLoading, setAlertsLoading] = useState(false);

  // AI Analyst
  const [question, setQuestion] = useState("What is the top forecasted product and simulated reorder advice?");
  const [chatHistory, setChatHistory] = useState<{ q: string; res: any }[]>([]);
  const [aiBusy, setAiBusy] = useState(false);

  // Models & Users
  const [modelsData, setModelsData] = useState<any>(null);
  const [confirmModelAction, setConfirmModelAction] = useState<{ version: string; action: "promote" | "rollback" } | null>(null);
  const [usersData, setUsersData] = useState<any>(null);
  const [auditLogs, setAuditLogs] = useState<any[]>([]);
  const [newUserEmail, setNewUserEmail] = useState("");
  const [newUserPass, setNewUserPass] = useState("");
  const [newUserRole, setNewUserRole] = useState("Viewer");

  useEffect(() => {
    document.documentElement.setAttribute("data-theme", darkMode ? "dark" : "light");
    localStorage.setItem("salesiq_theme", darkMode ? "dark" : "light");
  }, [darkMode]);

  useEffect(() => {
    const token = localStorage.getItem("ssip_token");
    if (!token) {
      setAuthChecked(true);
      return;
    }
    apiFetch<User>("/auth/me")
      .then((u) => setUser(u))
      .catch(() => {
        localStorage.removeItem("ssip_token");
        localStorage.removeItem("ssip_csrf");
      })
      .finally(() => setAuthChecked(true));
  }, []);

  function refreshCatalog() {
    apiFetch<Catalog>("/catalog")
      .then((c) => {
        setCatalog(c);
        if (c.stores[0]) setSelectedStore(c.stores[0].store_id);
        if (c.items[0]) setSelectedItem(c.items[0].item_id);
      })
      .catch((e) => setGlobalError(e.message));
  }

  useEffect(() => {
    if (!user) return;
    refreshCatalog();
    apiFetch<{ items: any[] }>("/alerts").then((r) => setAlerts(r.items || [])).catch(() => {});
  }, [user]);

  useEffect(() => {
    if (!user) return;
    setGlobalError(null);
    if (screen === "overview") loadOverview();
    if (screen === "forecast") loadForecasts();
    if (screen === "whatif") loadWhatIfDefaults();
    if (screen === "inventory") loadInventory();
    if (screen === "alerts") loadAlerts();
    if (screen === "models" && user.role === "Admin") loadModels();
    if (screen === "users" && user.role === "Admin") loadUsersAndAudit();
  }, [user, screen, selectedStore, selectedCategory, selectedItem, fcLevel, startDate, endDate]);

  async function handleLogin(e: React.FormEvent) {
    e.preventDefault();
    setLoginError(null);
    setLoginBusy(true);
    try {
      const res = await apiFetch<{ access_token: string; csrf_token: string; user: User }>("/auth/login", {
        method: "POST",
        body: JSON.stringify({ email, password }),
      });
      localStorage.setItem("ssip_token", res.access_token);
      localStorage.setItem("ssip_csrf", res.csrf_token);
      setUser(res.user);
      setScreen("overview");
    } catch (err: any) {
      setLoginError(err.message);
    } finally {
      setLoginBusy(false);
    }
  }

  async function handleLogout() {
    try {
      await apiFetch("/auth/logout", { method: "POST" });
    } catch {
      // ignore
    }
    localStorage.removeItem("ssip_token");
    localStorage.removeItem("ssip_csrf");
    setUser(null);
  }

  async function loadOverview() {
    setSummaryLoading(true);
    try {
      const params = new URLSearchParams();
      if (selectedStore) params.set("store_id", selectedStore);
      if (selectedCategory) params.set("cat_id", selectedCategory);
      if (selectedItem) params.set("item_id", selectedItem);
      if (startDate) params.set("start_date", startDate);
      if (endDate) params.set("end_date", endDate);
      const data = await apiFetch(`/sales/summary?${params.toString()}`);
      setSummary(data);
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setSummaryLoading(false);
    }
  }

  async function loadForecasts() {
    setFcLoading(true);
    try {
      const nodeId =
        fcLevel === "item"
          ? `${selectedStore}:${selectedItem}`
          : fcLevel === "store"
          ? selectedStore
          : fcLevel === "category"
          ? `${selectedStore}:${selectedCategory || "FOODS"}`
          : "";
      const qs = new URLSearchParams({ level: fcLevel, limit: "200" });
      if (nodeId) qs.set("node_id", nodeId);
      const fc = await apiFetch(`/forecasts?${qs.toString()}`);
      setForecasts(fc);

      const histParams = new URLSearchParams({ store_id: selectedStore, item_id: selectedItem });
      const sum = await apiFetch(`/sales/summary?${histParams.toString()}`);
      setSummary(sum);

      if (fcLevel === "item") {
        const exp = await apiFetch(`/forecasts/explanations?node_id=${encodeURIComponent(`${selectedStore}:${selectedItem}`)}`);
        setExplanations(exp);
      } else {
        setExplanations(null);
      }
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setFcLoading(false);
    }
  }

  async function loadWhatIfDefaults() {
    setWhatifResult(null);
    setPriceRange(null);
    if (!selectedStore || !selectedItem) return;
    const qs = new URLSearchParams({ store_id: selectedStore, item_id: selectedItem });
    try {
      const def = await apiFetch<any>(`/scenarios/price/defaults?${qs.toString()}`);
      if (def?.base_price) {
        setBasePriceEst(Number(def.base_price));
        setPricePctDelta(0);
        setPlannedPrice(Number(def.base_price).toFixed(2));
        setPriceRange(def.observed_price_range || null);
        return;
      }
    } catch {
      // fallback to sales summary if defaults endpoint not yet available
    }
    try {
      const data = await apiFetch<any>(`/sales/summary?${qs.toString()}`);
      const units = Number(data?.kpis?.total_units || 0);
      const rev = Number(data?.kpis?.estimated_revenue || 0);
      if (units > 0 && rev > 0) {
        const avg = Number((rev / units).toFixed(2));
        setBasePriceEst(avg);
        setPricePctDelta(0);
        setPlannedPrice(avg.toFixed(2));
      }
    } catch {
      // ignore fallback error
    }
  }

  async function runWhatIf(overridePrice?: number) {
    const targetPrice = overridePrice ?? parseFloat(plannedPrice);
    setWhatifBusy(true);
    setGlobalError(null);
    try {
      const res = await apiFetch<any>("/scenarios/price", {
        method: "POST",
        body: JSON.stringify({
          store_id: selectedStore,
          item_id: selectedItem,
          planned_price: targetPrice,
        }),
      });
      setWhatifResult(res);
      if (res.base_price) setBasePriceEst(res.base_price);
      if (res.observed_price_range) setPriceRange(res.observed_price_range);
    } catch (e: any) {
      const m = String(e.message || "").match(/\[(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)\]/);
      if (m) {
        const minP = parseFloat(m[1]);
        const maxP = parseFloat(m[2]);
        setPriceRange({ min: minP, max: maxP });
        if (basePriceEst < minP || basePriceEst > maxP) {
          const mid = Number(((minP + maxP) / 2).toFixed(2));
          setBasePriceEst(mid);
          setPricePctDelta(0);
          setPlannedPrice(mid.toFixed(2));
        }
      }
      setGlobalError(e.message);
    } finally {
      setWhatifBusy(false);
    }
  }

  function handleSliderChange(pct: number) {
    setPricePctDelta(pct);
    const nextPrice = Math.max(0.1, Number((basePriceEst * (1 + pct / 100)).toFixed(2)));
    setPlannedPrice(nextPrice.toFixed(2));
  }

  async function loadInventory() {
    setInvBusy(true);
    try {
      const data = await apiFetch<{ items: any[] }>("/inventory/recommendations");
      setRecs(data.items || []);
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setInvBusy(false);
    }
  }

  async function saveInventoryInputs(e: React.FormEvent) {
    e.preventDefault();
    setInvBusy(true);
    setGlobalError(null);
    try {
      await apiFetch("/inventory/inputs", {
        method: "PUT",
        body: JSON.stringify({
          store_id: selectedStore,
          item_id: selectedItem,
          on_hand: parseFloat(invOnHand),
          on_order: 0,
          lead_time_days: parseInt(invLeadTime, 10),
          service_level: parseFloat(invServiceLevel),
        }),
      });
      await loadInventory();
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setInvBusy(false);
    }
  }

  async function runPolicySim() {
    setInvBusy(true);
    setGlobalError(null);
    try {
      const res = await apiFetch("/inventory/simulations", {
        method: "POST",
        body: JSON.stringify({
          store_id: selectedStore,
          item_id: selectedItem,
          starting_stock: parseFloat(invOnHand) || 50,
          lead_time_days: parseInt(invLeadTime, 10) || 3,
          service_level: parseFloat(invServiceLevel) || 0.95,
        }),
      });
      setSimResult(res);
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setInvBusy(false);
    }
  }

  async function loadAlerts() {
    setAlertsLoading(true);
    try {
      const res = await apiFetch<{ items: any[] }>("/alerts");
      setAlerts(res.items || []);
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setAlertsLoading(false);
    }
  }

  async function actOnAlert(alertId: string, status: "reviewed" | "dismissed") {
    try {
      await apiFetch(`/alerts/${alertId}`, { method: "PATCH", body: JSON.stringify({ status }) });
      await loadAlerts();
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function askAssistant(e: React.FormEvent) {
    e.preventDefault();
    const q = question.trim();
    if (!q) return;
    setAiBusy(true);
    setGlobalError(null);
    try {
      const res = await apiFetch("/assistant/query", { method: "POST", body: JSON.stringify({ question: q }) });
      setChatHistory((prev) => [...prev, { q, res }]);
      setQuestion("");
    } catch (e: any) {
      setGlobalError(e.message);
    } finally {
      setAiBusy(false);
    }
  }

  async function loadModels() {
    try {
      const res = await apiFetch("/models");
      setModelsData(res);
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function executeModelAction() {
    if (!confirmModelAction) return;
    try {
      await apiFetch(`/models/${encodeURIComponent(confirmModelAction.version)}/${confirmModelAction.action}`, {
        method: "POST",
      });
      setConfirmModelAction(null);
      await loadModels();
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function triggerPipeline() {
    try {
      await apiFetch("/pipeline-runs", {
        method: "POST",
        body: JSON.stringify({ type: "ingest_and_score", retrain: false }),
      });
      await loadModels();
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function loadUsersAndAudit() {
    try {
      const [u, a] = await Promise.all([apiFetch<{ items: any[] }>("/users"), apiFetch<{ items: any[] }>("/audit-logs")]);
      setUsersData(u.items || []);
      setAuditLogs(a.items || []);
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function createUser(e: React.FormEvent) {
    e.preventDefault();
    try {
      await apiFetch("/users", {
        method: "POST",
        body: JSON.stringify({ email: newUserEmail, password: newUserPass, role: newUserRole }),
      });
      setNewUserEmail("");
      setNewUserPass("");
      await loadUsersAndAudit();
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  async function toggleUserActive(targetUser: User) {
    try {
      await apiFetch(`/users/${targetUser.user_id}`, {
        method: "PATCH",
        body: JSON.stringify({ active: !targetUser.active }),
      });
      await loadUsersAndAudit();
    } catch (e: any) {
      setGlobalError(e.message);
    }
  }

  const openAlertsCount = useMemo(() => alerts.filter((a) => a.status === "open").length, [alerts]);
  const filteredRecs = useMemo(
    () => recs.filter((r) => !invSearch || `${r.store_id}:${r.item_id}`.toLowerCase().includes(invSearch.toLowerCase())),
    [recs, invSearch]
  );
  const filteredAlerts = useMemo(
    () => (alertFilter === "all" ? alerts : alerts.filter((a) => a.status === alertFilter || a.severity === alertFilter)),
    [alerts, alertFilter]
  );

  const forecastStats = useMemo(() => {
    const items = forecasts?.items || [];
    if (!items.length) return null;
    const totalPt = items.reduce((acc: number, x: any) => acc + Number(x.point || 0), 0);
    const totalQ10 = items.reduce((acc: number, x: any) => acc + Number(x.q10 || 0), 0);
    const totalQ90 = items.reduce((acc: number, x: any) => acc + Number(x.q90 || 0), 0);
    return {
      totalPt: Math.round(totalPt),
      avgDaily: (totalPt / items.length).toFixed(1),
      totalQ10: Math.round(totalQ10),
      totalQ90: Math.round(totalQ90),
    };
  }, [forecasts]);

  if (!authChecked) {
    return (
      <div className="login-page">
        <div className="login-card-wrap">
          <div className="login-card">
            <div className="skeleton" style={{ height: 32, marginBottom: 16 }} />
            <div className="skeleton" style={{ height: 42, marginBottom: 12 }} />
            <div className="skeleton" style={{ height: 42 }} />
          </div>
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <div className="login-page">
        <header className="login-header">
          <div className="brand-mark">
            <div className="brand-icon"><SalesIQLogo /></div>
            <span className="brand-title">SalesIQ</span>
            <span className="badge badge-square badge-neutral">Sample data</span>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => setDarkMode((d) => !d)}
            aria-label="Toggle dark mode"
          >
            <span className="material-symbols-outlined">{darkMode ? "light_mode" : "dark_mode"}</span>
            <span>{darkMode ? "Light" : "Dark"}</span>
          </button>
        </header>

        <main className="login-card-wrap">
          <div className="login-card">
            <div style={{ marginBottom: 24 }}>
              <h1 className="page-title">Sign in to SalesIQ</h1>
              <p className="page-subtitle" style={{ marginTop: 6 }}>
                Access 28-day demand forecasts, inventory reorder guidance, and data connections.
              </p>
            </div>

            {loginError && (
              <div className="alert-banner alert-error" role="alert" style={{ marginBottom: 18 }}>
                <div style={{ display: "flex", gap: 8 }}>
                  <span className="material-symbols-outlined">error</span>
                  <div>
                    <strong style={{ display: "block" }}>Incorrect email or password</strong>
                    <span>{loginError}</span>
                  </div>
                </div>
              </div>
            )}

            <form onSubmit={handleLogin} style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              <label style={{ display: "flex", flexDirection: "column", gap: 6, fontWeight: 500 }}>
                Work email
                <input
                  className="input"
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="name@company.com"
                  required
                />
              </label>

              <label style={{ display: "flex", flexDirection: "column", gap: 6, fontWeight: 500 }}>
                Password
                <div style={{ position: "relative" }}>
                  <input
                    className="input"
                    style={{ width: "100%", paddingRight: 40 }}
                    type={showPassword ? "text" : "password"}
                    value={password}
                    onChange={(e) => setPassword(e.target.value)}
                    required
                  />
                  <button
                    type="button"
                    onClick={() => setShowPassword((s) => !s)}
                    aria-label={showPassword ? "Hide password" : "Show password"}
                    style={{
                      position: "absolute",
                      right: 10,
                      top: "50%",
                      transform: "translateY(-50%)",
                      background: "transparent",
                      border: 0,
                      cursor: "pointer",
                      color: "var(--outline)",
                    }}
                  >
                    <span className="material-symbols-outlined">{showPassword ? "visibility_off" : "visibility"}</span>
                  </button>
                </div>
              </label>

              <button className="btn" type="submit" disabled={loginBusy} style={{ width: "100%", marginTop: 4, padding: "10px 16px" }}>
                {loginBusy ? "Signing in..." : "Sign in"}
              </button>
            </form>

            <div style={{ marginTop: 24, paddingTop: 16, borderTop: "1px solid var(--border)" }}>
              <p className="kpi-label" style={{ margin: "0 0 8px" }}>Select demo role (click to fill credentials)</p>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 8 }}>
                {[
                  { label: "Viewer", desc: "Read-only", email: "viewer@ssip.example.com", pass: "ViewerPass123!" },
                  { label: "Analyst", desc: "Plans & alerts", email: "analyst@ssip.example.com", pass: "AnalystPass123!" },
                  { label: "Admin", desc: "Models & users", email: "admin@ssip.example.com", pass: "AdminPass123!" },
                ].map((preset) => {
                  const selected = email.trim().toLowerCase() === preset.email;
                  return (
                    <button
                      key={preset.label}
                      type="button"
                      onClick={() => {
                        setEmail(preset.email);
                        setPassword(preset.pass);
                        setLoginError(null);
                      }}
                      style={{
                        textAlign: "left",
                        cursor: "pointer",
                        padding: 8,
                        borderRadius: 8,
                        color: "var(--text)",
                        background: selected ? "var(--primary-tint)" : "var(--surface-low)",
                        border: `1px solid ${selected ? "var(--primary)" : "var(--border)"}`,
                      }}
                    >
                      <strong style={{ display: "block", fontSize: 12, color: selected ? "var(--primary)" : "var(--text)" }}>
                        {preset.label}
                      </strong>
                      <span className="kpi-label">{preset.desc}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>
        </main>

        <footer className="login-footer">
          <span className="kpi-label">SalesIQ · Retail Demand & Inventory Platform</span>
          <span className="kpi-label">WCAG AA · Encrypted Credentials</span>
        </footer>
      </div>
    );
  }

  const canEdit = user.role === "Analyst" || user.role === "Admin";
  const isAdmin = user.role === "Admin";
  const initials = user.email.slice(0, 2).toUpperCase();

  const navItems: { id: Screen; label: string; icon: string; badge?: number; visible: boolean }[] = [
    { id: "overview", label: "Overview", icon: "dashboard", visible: true },
    { id: "data", label: "Data", icon: "database", visible: true },
    { id: "forecast", label: "Forecast", icon: "trending_up", visible: true },
    { id: "whatif", label: "What-if", icon: "tune", visible: canEdit },
    { id: "inventory", label: "Inventory", icon: "inventory_2", visible: true },
    { id: "alerts", label: "Alerts", icon: "notifications_active", badge: openAlertsCount || undefined, visible: true },
    { id: "assistant", label: "AI analyst", icon: "smart_toy", visible: canEdit },
    { id: "models", label: "Model health", icon: "monitoring", visible: isAdmin },
    { id: "users", label: "Admin", icon: "admin_panel_settings", visible: isAdmin },
  ];

  const liveModel = (modelsData?.models || []).find((m: any) => m.stage === "production");

  return (
    <div className="app-shell">
      <aside className={`sidebar ${sidebarOpen ? "open" : ""}`}>
        <div>
          <div className="brand-row">
            <div className="brand-mark">
              <div className="brand-icon"><SalesIQLogo /></div>
              <span className="brand-title">SalesIQ</span>
            </div>
            <span className="badge badge-square badge-neutral">v1.1</span>
          </div>

          <nav className="nav-list" aria-label="Main navigation">
            {navItems
              .filter((n) => n.visible)
              .map((n) => (
                <button
                  key={n.id}
                  className={`nav-btn ${screen === n.id ? "active" : ""}`}
                  aria-current={screen === n.id ? "page" : undefined}
                  onClick={() => {
                    setScreen(n.id);
                    setSidebarOpen(false);
                  }}
                >
                  <span className="nav-btn-left">
                    <span className="material-symbols-outlined">{n.icon}</span>
                    <span>{n.label}</span>
                  </span>
                  {n.badge !== undefined && (
                    <span className="badge badge-high tabular-nums">{n.badge}</span>
                  )}
                </button>
              ))}
          </nav>
        </div>

        <div className="sidebar-footer">
          <div className="user-chip">
            <div className="avatar-circle">{initials}</div>
            <div style={{ minWidth: 0 }}>
              <div style={{ fontSize: 13, fontWeight: 500, overflow: "hidden", textOverflow: "ellipsis" }}>
                {user.email}
              </div>
              <div className="kpi-label">{user.role} · {user.workspace_id}</div>
            </div>
          </div>
          <button className="btn btn-secondary btn-sm" onClick={handleLogout} style={{ width: "100%" }}>
            <span className="material-symbols-outlined">logout</span>
            <span>Sign out</span>
          </button>
        </div>
      </aside>

      <div className="workspace-area">
        <header className="top-header">
          <div className="filter-group">
            <button
              type="button"
              className="btn btn-secondary btn-sm mobile-menu-btn"
              onClick={() => setSidebarOpen((o) => !o)}
              aria-label="Toggle navigation menu"
            >
              <span className="material-symbols-outlined">menu</span>
            </button>
            <select
              aria-label="Store filter"
              className="select"
              value={selectedStore}
              onChange={(e) => setSelectedStore(e.target.value)}
            >
              {(catalog?.stores || []).map((s) => (
                <option key={s.store_id} value={s.store_id}>Store: {s.store_id}</option>
              ))}
            </select>
            <select
              aria-label="Category filter"
              className="select"
              value={selectedCategory}
              onChange={(e) => setSelectedCategory(e.target.value)}
            >
              <option value="">Category: All</option>
              {(catalog?.categories || []).map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </select>
            <select
              aria-label="Product filter"
              className="select font-mono"
              value={selectedItem}
              onChange={(e) => setSelectedItem(e.target.value)}
            >
              {(catalog?.items || []).map((it) => (
                <option key={it.item_id} value={it.item_id}>
                  {it.item_id} ({it.demand_class || "smooth"})
                </option>
              ))}
            </select>
          </div>

          <div className="header-actions">
            {forecasts?.forecast_origin && (
              <span className="badge badge-square badge-neutral font-mono">
                <span className="material-symbols-outlined" style={{ fontSize: 14 }}>calendar_today</span>
                <span>Origin: {forecasts.forecast_origin}</span>
              </span>
            )}
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => setDarkMode((d) => !d)}
              aria-label="Toggle light or dark mode"
            >
              <span className="material-symbols-outlined">{darkMode ? "light_mode" : "dark_mode"}</span>
              <span>{darkMode ? "Light" : "Dark"}</span>
            </button>
          </div>
        </header>

        <main className="main-content">
          {globalError && (
            <div className="alert-banner alert-error" role="alert">
              <div style={{ display: "flex", gap: 8 }}>
                <span className="material-symbols-outlined">error</span>
                <span>{globalError}</span>
              </div>
              <button type="button" className="btn btn-secondary btn-sm" onClick={() => setGlobalError(null)}>
                Dismiss
              </button>
            </div>
          )}

          {screen === "data" && (
            <DataConnectionsView
              role={user.role}
              onDataReady={() => {
                refreshCatalog();
                setScreen("forecast");
              }}
            />
          )}

          {screen === "overview" && (
            <>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Store Overview · <span className="font-mono">{selectedStore}</span></h1>
                  <p className="page-subtitle">
                    Historical retail sales &amp; demand summary
                    {summary?.data_fresh_as_of ? ` · Data fresh as of ${new Date(summary.data_fresh_as_of).toLocaleString()}` : ""}
                  </p>
                </div>
                <div className="toolbar">
                  <input className="input" type="date" aria-label="Start date" value={startDate} onChange={(e) => setStartDate(e.target.value)} />
                  <input className="input" type="date" aria-label="End date" value={endDate} onChange={(e) => setEndDate(e.target.value)} />
                </div>
              </div>

              {summaryLoading ? (
                <div className="grid-12">
                  {[1, 2, 3, 4].map((k) => (
                    <div key={k} className="col-3 skeleton" style={{ height: 112 }} />
                  ))}
                  <div className="col-12 skeleton" style={{ height: 280 }} />
                </div>
              ) : !summary || summary.kpis.days === 0 ? (
                <div className="card" style={{ textAlign: "center", padding: 48 }}>
                  <span className="material-symbols-outlined" style={{ fontSize: 36, color: "var(--outline)" }}>database</span>
                  <h2 className="card-title" style={{ marginTop: 8 }}>No sales data in this workspace yet</h2>
                  <p className="kpi-meta">Connect your CSV, database, or sample M5 data from the Data tab.</p>
                  <button className="btn" style={{ marginTop: 14 }} onClick={() => setScreen("data")}>
                    Open Data Connections
                  </button>
                </div>
              ) : (
                <div className="grid-12">
                  <article className="card col-3">
                    <div className="card-header" style={{ marginBottom: 4 }}>
                      <span className="kpi-label">Total units sold</span>
                      <span className="material-symbols-outlined" style={{ color: "var(--outline)" }}>shopping_basket</span>
                    </div>
                    <div className="kpi-value">{summary.kpis.total_units.toLocaleString()}</div>
                    <div className="kpi-meta">{summary.kpis.days} active days</div>
                  </article>

                  <article className="card col-3">
                    <div className="card-header" style={{ marginBottom: 4 }}>
                      <span className="kpi-label">Estimated revenue</span>
                      <span className="material-symbols-outlined" style={{ color: "var(--outline)" }}>payments</span>
                    </div>
                    <div className="kpi-value">${summary.kpis.estimated_revenue.toLocaleString()}</div>
                    <div className="kpi-meta">Units × sell price</div>
                  </article>

                  <article className="card col-3">
                    <div className="card-header" style={{ marginBottom: 4 }}>
                      <span className="kpi-label">Avg daily units</span>
                      <span className="material-symbols-outlined" style={{ color: "var(--primary)" }}>trending_up</span>
                    </div>
                    <div className="kpi-value" style={{ color: "var(--primary)" }}>{summary.kpis.avg_daily_units}</div>
                    <div className="kpi-meta">Selected scope average</div>
                  </article>

                  <article className="card col-3">
                    <div className="card-header" style={{ marginBottom: 4 }}>
                      <span className="kpi-label">Active SKUs</span>
                      <span className="badge badge-square badge-neutral">Batch</span>
                    </div>
                    <div className="kpi-value">{catalog?.items.length || 0}</div>
                    <div className="kpi-meta">Store {selectedStore}</div>
                  </article>

                  <section className="card col-8">
                    <div className="card-header">
                      <div>
                        <h2 className="card-title">Daily sales trend</h2>
                        <p className="page-subtitle">Units sold over recent days</p>
                      </div>
                    </div>
                    <SalesTrendChart data={summary.trend || []} />
                  </section>

                  <section className="card col-4">
                    <div className="card-header">
                      <h2 className="card-title">Weekday seasonality</h2>
                      <span className="kpi-label">Avg units/day</span>
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                      {(() => {
                        const maxW = Math.max(1, ...(summary.seasonality || []).map((s: any) => s.avg_units));
                        return (summary.seasonality || []).map((s: any) => (
                          <div key={s.weekday}>
                            <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13, marginBottom: 4 }}>
                              <span>{s.weekday}</span>
                              <span className="tabular-nums font-mono">{s.avg_units}</span>
                            </div>
                            <div className="driver-bar-track">
                              <div
                                className="driver-bar-fill"
                                style={{ width: `${Math.round((s.avg_units / maxW) * 100)}%`, background: "var(--primary)" }}
                              />
                            </div>
                          </div>
                        ));
                      })()}
                    </div>
                  </section>

                  <section className="table-wrap col-12">
                    <div style={{ padding: "16px 20px", borderBottom: "1px solid var(--border)", display: "flex", justifyContent: "space-between" }}>
                      <h2 className="card-title">Top &amp; bottom products</h2>
                      <span className="kpi-label">Ranked by total units sold</span>
                    </div>
                    <div className="table-scroll">
                      <table>
                        <thead>
                          <tr>
                            <th>Product SKU</th>
                            <th>Rank group</th>
                            <th style={{ textAlign: "right" }}>Units sold</th>
                            <th style={{ textAlign: "right" }}>Estimated revenue</th>
                          </tr>
                        </thead>
                        <tbody>
                          {summary.top_products.map((p: any) => (
                            <tr key={`top-${p.item_id}`}>
                              <td className="font-mono" style={{ color: "var(--primary)" }}>{p.item_id}</td>
                              <td><span className="badge badge-low"><span className="badge-dot" />Top performer</span></td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{p.units.toLocaleString()}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>${p.estimated_revenue.toLocaleString()}</td>
                            </tr>
                          ))}
                          {summary.bottom_products.slice(0, 3).map((p: any) => (
                            <tr key={`bot-${p.item_id}`}>
                              <td className="font-mono">{p.item_id}</td>
                              <td><span className="badge badge-neutral">Low volume</span></td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{p.units.toLocaleString()}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>${p.estimated_revenue.toLocaleString()}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
              )}
            </>
          )}

          {screen === "forecast" && (
            <>
              <div className="page-header">
                <div>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <h1 className="page-title">28-Day Demand Forecast</h1>
                    <span className="badge badge-square badge-neutral font-mono">{selectedItem} · {selectedStore}</span>
                  </div>
                  <p className="page-subtitle">
                    {forecasts?.model_version ? `Model ${forecasts.model_version}` : "No live model"} · Batch-updated after each sync
                  </p>
                </div>
                <div className="toolbar">
                  <select className="select" aria-label="Hierarchy level" value={fcLevel} onChange={(e) => setFcLevel(e.target.value)}>
                    <option value="item">Level: Item</option>
                    <option value="department">Level: Department</option>
                    <option value="category">Level: Category</option>
                    <option value="store">Level: Store</option>
                  </select>
                  <button
                    className="btn btn-secondary"
                    onClick={() => downloadCsv("forecasts", fcLevel === "item" ? `${selectedStore}:${selectedItem}` : undefined)}
                  >
                    <span className="material-symbols-outlined">download</span>
                    <span>Export CSV</span>
                  </button>
                </div>
              </div>

              {fcLoading ? (
                <div className="grid-12">
                  <div className="col-4 skeleton" style={{ height: 110 }} />
                  <div className="col-4 skeleton" style={{ height: 110 }} />
                  <div className="col-4 skeleton" style={{ height: 110 }} />
                  <div className="col-12 skeleton" style={{ height: 300 }} />
                </div>
              ) : !forecasts || forecasts.items.length === 0 ? (
                <div className="card" style={{ textAlign: "center", padding: 48 }}>
                  <h2 className="card-title">No forecasts generated yet</h2>
                  <p className="kpi-meta">Connect a dataset or run onboarding in the Data tab to generate your first forecast.</p>
                </div>
              ) : (
                <div className="grid-12">
                  {forecastStats && (
                    <>
                      <article className="card col-4">
                        <div className="card-header" style={{ marginBottom: 4 }}>
                          <span className="kpi-label">Forecast units (horizon)</span>
                          <span className="material-symbols-outlined" style={{ color: "var(--primary)" }}>inventory</span>
                        </div>
                        <div className="kpi-value">{forecastStats.totalPt.toLocaleString()}</div>
                        <div className="kpi-meta tabular-nums">avg {forecastStats.avgDaily} / day</div>
                      </article>

                      <article className="card col-4">
                        <div className="card-header" style={{ marginBottom: 4 }}>
                          <span className="kpi-label">80% prediction range</span>
                          <span className="material-symbols-outlined" style={{ color: "var(--success)" }}>analytics</span>
                        </div>
                        <div className="kpi-value tabular-nums">{forecastStats.totalQ10} – {forecastStats.totalQ90}</div>
                        <div className="kpi-meta">Conformal calibrated interval</div>
                      </article>

                      <article className="card col-4">
                        <div className="card-header" style={{ marginBottom: 4 }}>
                          <span className="kpi-label">Forecast origin</span>
                          <span className="badge badge-square badge-primary">Batch</span>
                        </div>
                        <div className="kpi-value font-mono" style={{ fontSize: 22 }}>{forecasts.forecast_origin}</div>
                        <div className="kpi-meta">Data version: <span className="font-mono">{forecasts.data_version}</span></div>
                      </article>
                    </>
                  )}

                  {fcLevel === "item" && (
                    <section className="card col-8">
                      <div className="card-header">
                        <div>
                          <h2 className="card-title">Daily demand history &amp; forecast</h2>
                          <p className="page-subtitle">Shaded band shows 80% prediction range</p>
                        </div>
                        <div className="toolbar" style={{ fontSize: 12, color: "var(--muted)" }}>
                          <span>— Actual</span>
                          <span style={{ color: "var(--primary)" }}>--- Forecast</span>
                          <span>■ 80% range</span>
                        </div>
                      </div>
                      <ForecastChart
                        history={summary?.trend || []}
                        forecasts={forecasts.items}
                        originDate={forecasts.forecast_origin}
                      />
                    </section>
                  )}

                  {explanations && (
                    <section className="card col-4" style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 16 }}>
                      <div>
                        <div className="card-header">
                          <h2 className="card-title">Why this forecast</h2>
                          <span className="kpi-label">Plain drivers</span>
                        </div>
                        <p className="page-subtitle">Pre-reconciliation model attributions for {explanations.target_date}.</p>
                        <div style={{ display: "flex", flexDirection: "column", gap: 14, marginTop: 18 }}>
                          {(() => {
                            const drivers = explanations.drivers || [];
                            const maxAbs = Math.max(0.01, ...drivers.map((d: any) => Math.abs(Number(d.shap_value || 0))));
                            return drivers.map((d: any) => {
                              const pos = Number(d.shap_value) >= 0;
                              const pct = Math.min(100, Math.round((Math.abs(Number(d.shap_value)) / maxAbs) * 100));
                              return (
                                <div key={d.feature}>
                                  <div style={{ display: "flex", justifyContent: "space-between", fontSize: 13, marginBottom: 4 }}>
                                    <span style={{ fontWeight: 500 }}>{d.label || d.feature}</span>
                                    <span className="tabular-nums" style={{ color: pos ? "var(--success)" : "var(--error)", fontWeight: 500 }}>
                                      {pos ? "+" : "-"}{Math.abs(Number(d.shap_value)).toFixed(2)} u
                                    </span>
                                  </div>
                                  <div className="driver-bar-track">
                                    <div
                                      className="driver-bar-fill"
                                      style={{ width: `${pct}%`, background: pos ? "var(--primary)" : "var(--warn)" }}
                                    />
                                  </div>
                                </div>
                              );
                            });
                          })()}
                        </div>
                      </div>
                      <div style={{ padding: 12, borderRadius: 8, background: "var(--surface-low)", border: "1px solid var(--border)", fontSize: 12, color: "var(--muted)" }}>
                        Pre-reconciliation point: <strong className="tabular-nums">{explanations.raw_point}</strong> · Reconciled: <strong className="tabular-nums">{explanations.reconciled_point}</strong>
                      </div>
                    </section>
                  )}

                  <section className="table-wrap col-12">
                    <div style={{ padding: "14px 20px", borderBottom: "1px solid var(--border)", display: "flex", justifyContent: "space-between" }}>
                      <h2 className="card-title">Forecast schedule</h2>
                      <span className="kpi-label">Showing up to 28 horizon days</span>
                    </div>
                    <div className="table-scroll">
                      <table>
                        <thead>
                          <tr>
                            <th>Node</th>
                            <th>Target date</th>
                            <th style={{ textAlign: "right" }}>Forecast</th>
                            <th style={{ textAlign: "right" }}>Lower 80%</th>
                            <th style={{ textAlign: "right" }}>Median</th>
                            <th style={{ textAlign: "right" }}>Upper 80%</th>
                          </tr>
                        </thead>
                        <tbody>
                          {forecasts.items.slice(0, 28).map((f: any) => (
                            <tr key={`${f.node_id}-${f.target_date}`}>
                              <td className="font-mono">{f.node_id}</td>
                              <td className="font-mono">{f.target_date}</td>
                              <td className="tabular-nums" style={{ textAlign: "right", fontWeight: 600, color: "var(--primary)" }}>{f.point}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{f.q10}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{f.q50}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{f.q90}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
              )}
            </>
          )}

          {screen === "whatif" && (
            <>
              <div className="page-header">
                <div>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <h1 className="page-title">Price What-if Scenario</h1>
                    <span className="badge badge-sim">Estimate, not proven cause</span>
                  </div>
                  <p className="page-subtitle">
                    Test planned price changes within the observed historical range for <span className="font-mono">{selectedItem}</span> at <span className="font-mono">{selectedStore}</span>.
                  </p>
                </div>
              </div>

              <div className="grid-12">
                <div className="alert-banner alert-info col-6">
                  <div style={{ display: "flex", gap: 10 }}>
                    <span className="material-symbols-outlined">info</span>
                    <div>
                      <strong style={{ display: "block" }}>Model estimate, not proven causal effect</strong>
                      <span>Outputs reflect historical correlation in observed prices, not a controlled pricing experiment.</span>
                    </div>
                  </div>
                </div>

                {whatifResult?.low_variance_warning ? (
                  <div className="alert-banner alert-warn col-6">
                    <div style={{ display: "flex", gap: 10 }}>
                      <span className="material-symbols-outlined">warning</span>
                      <div>
                        <strong style={{ display: "block" }}>Low historical price variation</strong>
                        <span>{whatifResult.warnings.join(" ")}</span>
                      </div>
                    </div>
                  </div>
                ) : (
                  <div className="alert-banner alert-info col-6">
                    <div style={{ display: "flex", gap: 10 }}>
                      <span className="material-symbols-outlined">verified</span>
                      <div>
                        <strong style={{ display: "block" }}>Observed price range enforced</strong>
                        <span>Only prices observed in your historical dataset are permitted.</span>
                      </div>
                    </div>
                  </div>
                )}

                <section className="card col-5" style={{ display: "flex", flexDirection: "column", justifyContent: "space-between", gap: 16 }}>
                  <div>
                    <div className="card-header">
                      <h2 className="card-title">Price adjustment</h2>
                      <span className="badge badge-primary tabular-nums">{pricePctDelta > 0 ? `+${pricePctDelta}%` : `${pricePctDelta}%`}</span>
                    </div>

                    <div style={{ display: "flex", justifyContent: "space-between", marginBottom: 14 }}>
                      <div>
                        <span className="kpi-label">Scenario unit price</span>
                        <div className="kpi-value">${plannedPrice}</div>
                      </div>
                      <div style={{ textAlign: "right" }}>
                        <span className="kpi-label">Base price</span>
                        <div className="kpi-value" style={{ fontSize: 20, color: "var(--muted)" }}>${basePriceEst.toFixed(2)}</div>
                      </div>
                    </div>

                    <input
                      type="range"
                      min={-20}
                      max={20}
                      step={1}
                      value={pricePctDelta}
                      aria-label="Price change percentage"
                      onChange={(e) => handleSliderChange(Number(e.target.value))}
                      style={{ width: "100%", accentColor: "var(--primary)", cursor: "pointer" }}
                    />

                    <div className="toolbar" style={{ marginTop: 14 }}>
                      <label className="kpi-label">
                        Exact price ($){" "}
                        <input
                          className="input"
                          type="number"
                          step="0.01"
                          value={plannedPrice}
                          onChange={(e) => setPlannedPrice(e.target.value)}
                          style={{ width: 110, marginLeft: 6 }}
                        />
                      </label>
                      <button className="btn" onClick={() => runWhatIf()} disabled={whatifBusy}>
                        {whatifBusy ? "Simulating..." : "Compare scenario"}
                      </button>
                    </div>
                    {priceRange && (
                      <div className="kpi-meta font-mono" style={{ marginTop: 8 }}>
                        Allowed range: ${priceRange.min.toFixed(2)} – ${priceRange.max.toFixed(2)}
                      </div>
                    )}
                  </div>

                  <div style={{ paddingTop: 12, borderTop: "1px solid var(--border)", display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 8 }}>
                    <span className="kpi-label">Quick presets</span>
                    <div style={{ display: "flex", gap: 6 }}>
                      {[-15, -10, 0, 10].map((pct) => (
                        <button key={pct} type="button" className="btn btn-secondary btn-sm tabular-nums" onClick={() => handleSliderChange(pct)}>
                          {pct > 0 ? `+${pct}%` : `${pct}%`}
                        </button>
                      ))}
                    </div>
                  </div>
                </section>

                <section className="card col-7">
                  <div className="card-header">
                    <h2 className="card-title">Base case vs scenario (next 28 days)</h2>
                    <span className="kpi-label">Estimated</span>
                  </div>
                  {!whatifResult ? (
                    <p className="kpi-meta">Adjust the price slider or enter a planned price, then click <strong>Compare scenario</strong>.</p>
                  ) : (
                    <div className="grid-2">
                      <div style={{ padding: 16, borderRadius: 8, background: "var(--surface-low)", border: "1px solid var(--border)" }}>
                        <span className="kpi-label">Estimated demand (units)</span>
                        <div className="kpi-value" style={{ color: "var(--primary)" }}>{whatifResult.scenario_28d_units}</div>
                        <div className="kpi-meta tabular-nums">Base case: {whatifResult.base_28d_units} units</div>
                      </div>
                      <div style={{ padding: 16, borderRadius: 8, background: "var(--surface-low)", border: "1px solid var(--border)" }}>
                        <span className="kpi-label">Estimated revenue</span>
                        <div className="kpi-value">${whatifResult.scenario_28d_revenue}</div>
                        <div className="kpi-meta tabular-nums">
                          Base: ${whatifResult.base_28d_revenue} · Delta: {whatifResult.revenue_delta >= 0 ? "+" : ""}${whatifResult.revenue_delta}
                        </div>
                      </div>
                      <div style={{ gridColumn: "1 / -1", fontSize: 12, color: "var(--muted)" }}>
                        Observed historical range: <span className="font-mono">${whatifResult.observed_price_range.min} – ${whatifResult.observed_price_range.max}</span> · Estimated elasticity: <span className="font-mono">{whatifResult.estimated_elasticity}</span>
                      </div>
                    </div>
                  )}
                </section>
              </div>
            </>
          )}

          {screen === "inventory" && (
            <>
              <div className="page-header">
                <div>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                    <h1 className="page-title">Inventory &amp; Reorder Decisions</h1>
                    <span className="badge badge-sim">Simulated data where unprovided</span>
                  </div>
                  <p className="page-subtitle">
                    Safety stock and reorder points combine forecast uncertainty over supplier lead time. Real stock/lead time inputs replace simulated defaults automatically.
                  </p>
                </div>
                <button className="btn btn-secondary" onClick={() => downloadCsv("recommendations")}>
                  <span className="material-symbols-outlined">download</span>
                  <span>Export CSV</span>
                </button>
              </div>

              <div className="grid-12">
                <section className="table-wrap col-8">
                  <div style={{ padding: "12px 16px", borderBottom: "1px solid var(--border)", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
                    <input
                      className="input"
                      type="search"
                      placeholder="Search SKU..."
                      value={invSearch}
                      onChange={(e) => setInvSearch(e.target.value)}
                      style={{ minWidth: 220 }}
                    />
                    <span className="kpi-label">{filteredRecs.length} items</span>
                  </div>
                  <div className="table-scroll">
                    {invBusy && recs.length === 0 ? (
                      <div style={{ padding: 24 }}><div className="skeleton" style={{ height: 180 }} /></div>
                    ) : filteredRecs.length === 0 ? (
                      <div style={{ padding: 32, textAlign: "center" }}>No inventory recommendations available.</div>
                    ) : (
                      <table>
                        <thead>
                          <tr>
                            <th>Product</th>
                            <th style={{ textAlign: "right" }}>On hand</th>
                            <th style={{ textAlign: "right" }}>Lead time</th>
                            <th style={{ textAlign: "right" }}>Safety stock</th>
                            <th style={{ textAlign: "right" }}>ROP</th>
                            <th style={{ textAlign: "right" }}>Suggested order</th>
                            <th>Risk</th>
                            <th>Data source</th>
                          </tr>
                        </thead>
                        <tbody>
                          {filteredRecs.map((r) => {
                            const selected = r.store_id === selectedStore && r.item_id === selectedItem;
                            return (
                              <tr
                                key={r.recommendation_id}
                                className={selected ? "row-selected" : ""}
                                onClick={() => {
                                  setSelectedStore(r.store_id);
                                  setSelectedItem(r.item_id);
                                  setInvOnHand(String(r.on_hand));
                                  setInvLeadTime(String(r.lead_time_days));
                                  setInvServiceLevel(String(r.service_level));
                                }}
                                style={{ cursor: "pointer" }}
                              >
                                <td className="font-mono" style={{ color: selected ? "var(--primary)" : "var(--text)" }}>
                                  {r.store_id}:{r.item_id}
                                </td>
                                <td className="tabular-nums" style={{ textAlign: "right" }}>{r.on_hand}</td>
                                <td className="tabular-nums" style={{ textAlign: "right" }}>{r.lead_time_days} d</td>
                                <td className="tabular-nums" style={{ textAlign: "right" }}>{r.safety_stock}</td>
                                <td className="tabular-nums" style={{ textAlign: "right" }}>{r.rop}</td>
                                <td className="tabular-nums" style={{ textAlign: "right", fontWeight: 600, color: r.order_qty > 0 ? "var(--primary)" : "var(--muted)" }}>
                                  {r.order_qty}
                                </td>
                                <td>
                                  <span className={`badge badge-${r.risk_level}`}>
                                    <span className="badge-dot" />
                                    {r.risk_level.charAt(0).toUpperCase() + r.risk_level.slice(1)}
                                  </span>
                                </td>
                                <td>
                                  <span className={`badge ${r.is_simulated ? "badge-sim" : "badge-low"}`}>
                                    {r.is_simulated ? "Simulated" : "Real data"}
                                  </span>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    )}
                  </div>
                </section>

                <aside className="card col-4" style={{ display: "flex", flexDirection: "column", gap: 16 }}>
                  <div className="card-header" style={{ marginBottom: 0 }}>
                    <h2 className="card-title">Policy settings</h2>
                    <span className="badge badge-sim">Simulated</span>
                  </div>
                  <p className="page-subtitle" style={{ marginTop: -8 }}>
                    Editing <span className="font-mono">{selectedItem}</span>
                  </p>
                  {canEdit ? (
                    <form onSubmit={saveInventoryInputs} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                        Stock on hand
                        <input className="input" type="number" value={invOnHand} onChange={(e) => setInvOnHand(e.target.value)} />
                      </label>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                        Lead time (days)
                        <input className="input" type="number" min={1} max={30} value={invLeadTime} onChange={(e) => setInvLeadTime(e.target.value)} />
                      </label>
                      <label style={{ display: "flex", flexDirection: "column", gap: 4, fontSize: 13 }}>
                        Target service level
                        <input className="input" type="number" step="0.01" min={0.5} max={0.99} value={invServiceLevel} onChange={(e) => setInvServiceLevel(e.target.value)} />
                      </label>
                      <div style={{ display: "flex", gap: 8, marginTop: 4 }}>
                        <button className="btn" type="submit" disabled={invBusy} style={{ flex: 1 }}>Save &amp; recalculate</button>
                        <button className="btn btn-secondary" type="button" onClick={runPolicySim} disabled={invBusy}>Simulate policy</button>
                      </div>
                    </form>
                  ) : (
                    <p className="kpi-meta">Viewer access is read-only.</p>
                  )}

                  {simResult && (
                    <div style={{ paddingTop: 12, borderTop: "1px solid var(--border)" }}>
                      <h3 style={{ margin: "0 0 8px", fontSize: 14 }}>Policy simulation ({simResult.simulation_days}d)</h3>
                      <table>
                        <thead><tr><th>Policy</th><th>Fill rate</th><th>Cost</th></tr></thead>
                        <tbody>
                          <tr>
                            <td>Forecast ROP</td>
                            <td className="tabular-nums">{(simResult.forecast_policy.fill_rate * 100).toFixed(1)}%</td>
                            <td className="tabular-nums">${simResult.forecast_policy.total_cost}</td>
                          </tr>
                          <tr>
                            <td>Moving Avg</td>
                            <td className="tabular-nums">{(simResult.moving_average_policy.fill_rate * 100).toFixed(1)}%</td>
                            <td className="tabular-nums">${simResult.moving_average_policy.total_cost}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>
                  )}
                </aside>
              </div>
            </>
          )}

          {screen === "alerts" && (
            <>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Alerts &amp; Anomaly Monitoring</h1>
                  <p className="page-subtitle">Unusual demand spikes, data drift, and repeated sync failure alerts.</p>
                </div>
                <div className="toolbar">
                  {["all", "open", "high", "reviewed"].map((f) => (
                    <button
                      key={f}
                      type="button"
                      className={`btn btn-sm ${alertFilter === f ? "" : "btn-secondary"}`}
                      onClick={() => setAlertFilter(f)}
                    >
                      {f.charAt(0).toUpperCase() + f.slice(1)}
                    </button>
                  ))}
                </div>
              </div>

              <div className="table-wrap">
                {alertsLoading ? (
                  <div style={{ padding: 24 }}><div className="skeleton" style={{ height: 180 }} /></div>
                ) : filteredAlerts.length === 0 ? (
                  <div style={{ padding: 32, textAlign: "center" }}>No alerts matching this filter.</div>
                ) : (
                  <div className="table-scroll">
                    <table>
                      <thead>
                        <tr><th>Type</th><th>Severity</th><th>Entity</th><th>Message</th><th>Status</th>{canEdit && <th>Actions</th>}</tr>
                      </thead>
                      <tbody>
                        {filteredAlerts.map((a) => (
                          <tr key={a.alert_id}>
                            <td className="font-mono">{a.type}</td>
                            <td>
                              <span className={`badge ${a.severity === "high" ? "badge-high" : "badge-medium"}`}>
                                <span className="badge-dot" />
                                {a.severity.charAt(0).toUpperCase() + a.severity.slice(1)}
                              </span>
                            </td>
                            <td className="font-mono">{a.entity}</td>
                            <td>{a.message}</td>
                            <td><span className="badge badge-neutral">{a.status}</span></td>
                            {canEdit && (
                              <td style={{ display: "flex", gap: 6 }}>
                                <button className="btn btn-secondary btn-sm" onClick={() => actOnAlert(a.alert_id, "reviewed")}>Review</button>
                                <button className="btn btn-secondary btn-sm" onClick={() => actOnAlert(a.alert_id, "dismissed")}>Dismiss</button>
                              </td>
                            )}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            </>
          )}

          {screen === "assistant" && (
            <>
              <div className="page-header">
                <div>
                  <h1 className="page-title">AI Analyst</h1>
                  <p className="page-subtitle">Ask questions about forecasts, drivers, and simulated inventory. Every answer cites exact tool outputs.</p>
                </div>
              </div>

              <div style={{ display: "flex", flexDirection: "column", gap: 16, maxWidth: 960 }}>
                {chatHistory.length === 0 ? (
                  <div className="card" style={{ textAlign: "center", padding: 36 }}>
                    <span className="material-symbols-outlined" style={{ fontSize: 36, color: "var(--outline)" }}>smart_toy</span>
                    <h2 className="card-title" style={{ marginTop: 8 }}>Start a conversation with SalesIQ Analyst</h2>
                    <p className="kpi-meta">Try asking about top forecasted products, stock risk, or open alerts.</p>
                  </div>
                ) : (
                  chatHistory.map((turn, idx) => (
                    <div key={idx} style={{ display: "flex", flexDirection: "column", gap: 12 }}>
                      <div style={{ display: "flex", justifyContent: "flex-end" }}>
                        <div style={{ maxWidth: 560, padding: "10px 16px", borderRadius: 12, background: "var(--primary)", color: "var(--on-primary)" }}>
                          {turn.q}
                        </div>
                      </div>
                      <article className="card">
                        <div style={{ display: "flex", alignItems: "center", gap: 8, marginBottom: 8 }}>
                          <span className="material-symbols-outlined" style={{ color: turn.res.answered ? "var(--primary)" : "var(--warn)" }}>
                            {turn.res.answered ? "smart_toy" : "info"}
                          </span>
                          <strong>{turn.res.answered ? "SalesIQ Analyst" : "Cannot answer from available data"}</strong>
                        </div>
                        <p style={{ margin: "0 0 12px", lineHeight: 1.5 }}>{turn.res.answer}</p>
                        {turn.res.evidence?.length > 0 && (
                          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
                            {turn.res.evidence.map((ev: any, evIdx: number) => (
                              <div
                                key={evIdx}
                                style={{ padding: 12, borderRadius: 8, background: "var(--surface-low)", border: "1px solid var(--border)" }}
                              >
                                {ev.tool === "get_item_forecasts" && (
                                  <>
                                    <div className="kpi-label" style={{ marginBottom: 6 }}>Top 28-Day Forecasts</div>
                                    <table>
                                      <thead>
                                        <tr><th>Product</th><th style={{ textAlign: "right" }}>Forecast (28d)</th><th style={{ textAlign: "right" }}>Origin</th></tr>
                                      </thead>
                                      <tbody>
                                        {(ev.items || []).map((it: any, j: number) => (
                                          <tr key={j}>
                                            <td className="font-mono">{it.node_id}</td>
                                            <td className="tabular-nums" style={{ textAlign: "right", fontWeight: 600 }}>{it.forecast_28d_units} units</td>
                                            <td className="font-mono" style={{ textAlign: "right" }}>{it.forecast_origin}</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </>
                                )}
                                {ev.tool === "get_inventory_recommendations" && (
                                  <>
                                    <div className="kpi-label" style={{ marginBottom: 6 }}>Simulated Reorder Priorities</div>
                                    <table>
                                      <thead>
                                        <tr><th>Product</th><th>Risk</th><th style={{ textAlign: "right" }}>ROP</th><th style={{ textAlign: "right" }}>Suggested Order</th></tr>
                                      </thead>
                                      <tbody>
                                        {(ev.recommendations || []).map((rec: any, j: number) => (
                                          <tr key={j}>
                                            <td className="font-mono">{rec.store_id}:{rec.item_id}</td>
                                            <td><span className={`badge badge-${rec.risk_level}`}>{rec.risk_level}</span></td>
                                            <td className="tabular-nums" style={{ textAlign: "right" }}>{rec.rop}</td>
                                            <td className="tabular-nums" style={{ textAlign: "right", fontWeight: 600 }}>{rec.order_qty} units</td>
                                          </tr>
                                        ))}
                                      </tbody>
                                    </table>
                                  </>
                                )}
                                {ev.tool === "get_sales_kpis" && (
                                  <div style={{ display: "flex", gap: 18, flexWrap: "wrap", fontSize: 13 }}>
                                    <span><strong>Date range:</strong> <span className="font-mono">{ev.date_range}</span></span>
                                    <span><strong>Products:</strong> <span className="tabular-nums">{ev.item_count}</span></span>
                                    <span><strong>Total sold:</strong> <span className="tabular-nums">{ev.total_units_sold} units</span></span>
                                  </div>
                                )}
                                {ev.tool === "get_open_alerts" && (
                                  <>
                                    <div className="kpi-label" style={{ marginBottom: 6 }}>Open Alerts ({ev.open_count})</div>
                                    {(ev.alerts || []).length === 0 ? (
                                      <span className="kpi-meta">No open alerts right now.</span>
                                    ) : (
                                      <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13 }}>
                                        {(ev.alerts || []).map((al: any, j: number) => (
                                          <li key={j}><strong>{al.entity}</strong> ({al.severity}): {al.message}</li>
                                        ))}
                                      </ul>
                                    )}
                                  </>
                                )}
                                {ev.tool === "get_model_health" && (
                                  <div style={{ display: "flex", gap: 18, flexWrap: "wrap", fontSize: 13 }}>
                                    <span><strong>Live model:</strong> <span className="font-mono">{ev.live_model || "None"}</span></span>
                                    {ev.metrics && (
                                      <>
                                        <span><strong>Test WRMSSE:</strong> <span className="tabular-nums">{ev.metrics.final_test_wrmsse}</span></span>
                                        <span><strong>80% coverage:</strong> <span className="tabular-nums">{ev.metrics.final_test_coverage_80}</span></span>
                                      </>
                                    )}
                                  </div>
                                )}
                              </div>
                            ))}
                            <details>
                              <summary className="kpi-label" style={{ cursor: "pointer" }}>View raw evidence (JSON)</summary>
                              <pre className="font-mono" style={{ margin: "6px 0 0", padding: 10, borderRadius: 6, background: "var(--surface-low)", overflowX: "auto" }}>
                                {JSON.stringify(turn.res.evidence, null, 2)}
                              </pre>
                            </details>
                          </div>
                        )}
                      </article>
                    </div>
                  ))
                )}

                <form onSubmit={askAssistant} className="card card-compact" style={{ display: "flex", gap: 10, alignItems: "center" }}>
                  <input
                    className="input"
                    style={{ flex: 1, border: 0, background: "transparent" }}
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    placeholder="Ask about a forecast, driver, or reorder quantity..."
                    aria-label="Ask AI analyst"
                  />
                  <button className="btn" type="submit" disabled={aiBusy}>
                    <span>{aiBusy ? "Thinking..." : "Ask analyst"}</span>
                    <span className="material-symbols-outlined">send</span>
                  </button>
                </form>
              </div>
            </>
          )}

          {screen === "models" && isAdmin && (
            <>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Model Health &amp; Governance</h1>
                  <p className="page-subtitle">Backtest accuracy, 80% range coverage, data drift, and production approvals.</p>
                </div>
                <button className="btn" onClick={triggerPipeline}>
                  <span className="material-symbols-outlined">play_arrow</span>
                  <span>Queue pipeline run</span>
                </button>
              </div>

              {!modelsData ? (
                <div className="skeleton" style={{ height: 260 }} />
              ) : (
                <div className="grid-12">
                  <article className="card col-4">
                    <span className="kpi-label">Live model WRMSSE</span>
                    <div className="kpi-value" style={{ color: "var(--success)" }}>
                      {liveModel?.metrics?.backtest_wrmsse ?? "-"}
                    </div>
                    <div className="kpi-meta">Reduced-scope internal metric</div>
                  </article>
                  <article className="card col-4">
                    <span className="kpi-label">80% range coverage</span>
                    <div className="kpi-value">
                      {liveModel?.metrics?.final_test_coverage_80 != null
                        ? `${(liveModel.metrics.final_test_coverage_80 * 100).toFixed(1)}%`
                        : "-"}
                    </div>
                    <div className="kpi-meta">Target band: 75% – 85%</div>
                  </article>
                  <article className="card col-4">
                    <span className="kpi-label">Data drift status</span>
                    <div style={{ marginTop: 10 }}>
                      <span className={`badge ${liveModel?.metrics?.drift?.drift_detected ? "badge-high" : "badge-low"}`}>
                        <span className="badge-dot" />
                        {liveModel?.metrics?.drift?.drift_detected ? "Drift detected" : "Low drift"}
                      </span>
                    </div>
                    <div className="kpi-meta">PSI: {liveModel?.metrics?.drift?.psi ?? 0}</div>
                  </article>

                  <section className="table-wrap col-12">
                    <div style={{ padding: "14px 20px", borderBottom: "1px solid var(--border)" }}>
                      <h2 className="card-title">Model versions</h2>
                    </div>
                    <div className="table-scroll">
                      <table>
                        <thead>
                          <tr><th>Version</th><th>Family</th><th>Stage</th><th>Gate</th><th style={{ textAlign: "right" }}>Backtest WRMSSE</th><th style={{ textAlign: "right" }}>80% coverage</th><th>Actions</th></tr>
                        </thead>
                        <tbody>
                          {modelsData.models.map((m: any) => (
                            <tr key={m.model_version} className={m.stage === "production" ? "row-selected" : ""}>
                              <td className="font-mono">{m.model_version}</td>
                              <td>{m.model_family}</td>
                              <td>
                                <span className={`badge ${m.stage === "production" ? "badge-low" : m.stage === "candidate" ? "badge-medium" : "badge-neutral"}`}>
                                  {m.stage}
                                </span>
                              </td>
                              <td>{m.gate_passed ? "PASS" : "FAIL"}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{m.metrics?.backtest_wrmsse}</td>
                              <td className="tabular-nums" style={{ textAlign: "right" }}>{m.metrics?.final_test_coverage_80}</td>
                              <td style={{ display: "flex", gap: 6 }}>
                                {m.stage !== "production" && m.gate_passed && (
                                  <button className="btn btn-sm" onClick={() => setConfirmModelAction({ version: m.model_version, action: "promote" })}>
                                    Approve model
                                  </button>
                                )}
                                {m.stage === "archived" && (
                                  <button className="btn btn-secondary btn-sm" onClick={() => setConfirmModelAction({ version: m.model_version, action: "rollback" })}>
                                    Roll back
                                  </button>
                                )}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                </div>
              )}
            </>
          )}

          {screen === "users" && isAdmin && (
            <>
              <div className="page-header">
                <div>
                  <h1 className="page-title">Admin &amp; Access Control</h1>
                  <p className="page-subtitle">Manage workspace users, roles, and immutable security audit logs.</p>
                </div>
              </div>

              <div className="card">
                <div className="card-header">
                  <h2 className="card-title">Create workspace user</h2>
                </div>
                <form onSubmit={createUser} className="toolbar" style={{ marginBottom: 16 }}>
                  <input className="input" type="email" placeholder="name@company.com" value={newUserEmail} onChange={(e) => setNewUserEmail(e.target.value)} required />
                  <input className="input" type="password" placeholder="Password (8+ chars)" value={newUserPass} onChange={(e) => setNewUserPass(e.target.value)} required />
                  <select className="select" value={newUserRole} onChange={(e) => setNewUserRole(e.target.value)}>
                    <option value="Viewer">Viewer</option>
                    <option value="Analyst">Analyst</option>
                    <option value="Admin">Admin</option>
                  </select>
                  <button className="btn" type="submit">Create user</button>
                </form>

                <div className="table-scroll">
                  <table>
                    <thead><tr><th>Email</th><th>Role</th><th>Status</th><th>Action</th></tr></thead>
                    <tbody>
                      {(usersData || []).map((u: User) => (
                        <tr key={u.user_id}>
                          <td>{u.email}</td>
                          <td><span className="badge badge-neutral">{u.role}</span></td>
                          <td><span className={`badge ${u.active ? "badge-low" : "badge-high"}`}><span className="badge-dot" />{u.active ? "Active" : "Disabled"}</span></td>
                          <td>
                            <button className="btn btn-secondary btn-sm" onClick={() => toggleUserActive(u)}>
                              {u.active ? "Disable" : "Enable"}
                            </button>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div className="table-wrap">
                <div style={{ padding: "14px 20px", borderBottom: "1px solid var(--border)" }}>
                  <h2 className="card-title">Audit log</h2>
                </div>
                <div className="table-scroll">
                  <table>
                    <thead><tr><th>Timestamp</th><th>Action</th><th>Target</th><th>User ID</th></tr></thead>
                    <tbody>
                      {auditLogs.map((l) => (
                        <tr key={l.log_id}>
                          <td className="font-mono">{l.timestamp}</td>
                          <td><span className="badge badge-neutral">{l.action}</span></td>
                          <td className="font-mono">{l.target}</td>
                          <td className="font-mono">{l.user_id || "-"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </>
          )}
        </main>
      </div>

      {confirmModelAction && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" aria-label="Confirm model stage change">
          <div className="card" style={{ maxWidth: 440, width: "100%" }}>
            <h2 className="card-title">
              {confirmModelAction.action === "promote" ? "Approve model" : "Roll back version"}: <span className="font-mono">{confirmModelAction.version}</span>?
            </h2>
            <p className="kpi-meta" style={{ margin: "10px 0 18px" }}>
              This will update the live production forecasting model and re-score forecasts for this workspace.
            </p>
            <div style={{ display: "flex", justifyContent: "flex-end", gap: 8 }}>
              <button className="btn btn-secondary" onClick={() => setConfirmModelAction(null)}>Cancel</button>
              <button
                className={`btn ${confirmModelAction.action === "rollback" ? "btn-danger" : ""}`}
                onClick={executeModelAction}
              >
                {confirmModelAction.action === "promote" ? "Approve model" : "Roll back version"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
