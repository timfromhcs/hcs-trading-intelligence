/** Minimal, explicit en/de labels. Untranslated strings stay in English. */

import { createContext, useCallback, useContext } from "react";

export type Locale = "en" | "de";

const STORAGE_KEY = "hcs.locale";

export const labels = {
  overview: { en: "Overview", de: "Übersicht" },
  markets: { en: "Markets", de: "Märkte" },
  world: { en: "World Monitor", de: "Weltbeobachtung" },
  portfolio: { en: "Portfolio", de: "Portfolio" },
  wallets: { en: "Wallets", de: "Wallets" },
  strategy: { en: "Strategy Lab", de: "Strategielabor" },
  risk: { en: "Risk Center", de: "Risikozentrum" },
  ledger: { en: "Execution Ledger", de: "Ausführungshistorie" },
  agents: { en: "Agents", de: "Agenten" },
  api: { en: "API & MCP", de: "API & MCP" },
  settings: { en: "Settings", de: "Einstellungen" },
  mode: { en: "Mode", de: "Modus" },
  offline: { en: "Offline", de: "Offline" },
  data_only: { en: "Data only", de: "Nur Daten" },
  paper: { en: "Paper (simulated)", de: "Papier (simuliert)" },
  live: { en: "LIVE (real funds)", de: "LIVE (echtes Geld)" },
  language: { en: "Language", de: "Sprache" },
  downloads: { en: "Downloads", de: "Downloads" },
  audit_json: { en: "Download audit events (JSON)", de: "Audit-Ereignisse herunterladen (JSON)" },
  bind_address: { en: "Bind address", de: "Bind-Adresse" },
  port: { en: "Port", de: "Port" },
  default_mode: { en: "Default mode", de: "Standardmodus" },
  network: { en: "Network", de: "Netzwerk" },
  execution: { en: "Execution", de: "Ausführung" },
  kill_switch: {
    en: "Kill switch: pause all execution",
    de: "Not-Aus: gesamte Ausführung pausieren",
  },
  unavailable_service: {
    en: "Local service unavailable. Displayed state may be outdated; do not assume execution is paused or clear.",
    de: "Lokaler Dienst nicht erreichbar. Angezeigter Zustand kann veraltet sein; von einer pausierten oder freigegebenen Ausführung ausgehen ist unzulässig.",
  },
  limited_de: {
    en: "Only navigation and status labels are translated. Reports stay in English.",
    de: "Nur Navigation und Statuslabels sind übersetzt. Berichte bleiben auf Englisch.",
  },
  stale_market_banner: {
    en: "Market data is stale or invalid. New orders are blocked until fresh data returns.",
    de: "Marktdaten sind veraltet oder ungültig. Neue Aufträge sind blockiert, bis frische Daten vorliegen.",
  },
  stale_market_sources: {
    en: "Affected sources:",
    de: "Betroffene Quellen:",
  },
  system_status: { en: "System status", de: "Systemstatus" },
  external_network: { en: "External network", de: "Externes Netzwerk" },
  enabled: { en: "Enabled", de: "Aktiviert" },
  disabled: { en: "Disabled", de: "Deaktiviert" },
  available: { en: "Available", de: "Verfügbar" },
  unavailable: { en: "Unavailable", de: "Nicht verfügbar" },
  browser_runtime: { en: "Browser runtime", de: "Browser-Laufzeitumgebung" },
  runtime_notice: {
    en: "Informational only. Browser capabilities never authorize an order or change a risk limit.",
    de: "Nur informativ. Browser-Fähigkeiten autorisieren niemals einen Auftrag oder ändern ein Risikolimit.",
  },
  capability_api: { en: "Local API", de: "Lokale API" },
  capability_market_data: { en: "Market data", de: "Marktdaten" },
  capability_portfolio: { en: "Paper portfolio", de: "Papier-Portfolio" },
  capability_paper_orders: { en: "Paper orders", de: "Papier-Aufträge" },
  capability_live_orders: { en: "Live orders", de: "Live-Aufträge" },
  capability_mcp: { en: "MCP", de: "MCP" },
  capability_wallet_snapshots: { en: "Wallet snapshots", de: "Wallet-Snapshots" },
  equity_heading: { en: "Equity and drawdown", de: "Eigenkapital und Drawdown" },
  capabilities_heading: { en: "Capabilities", de: "Fähigkeiten" },
  data_sources_heading: { en: "Data sources", de: "Datenquellen" },
  quality_fresh: { en: "Fresh", de: "Frisch" },
  quality_degraded: { en: "Degraded", de: "Beeinträchtigt" },
  quality_stale: { en: "Stale", de: "Veraltet" },
  quality_missing: { en: "No data yet", de: "Noch keine Daten" },
  quality_invalid: { en: "Invalid", de: "Ungültig" },
  source_disabled: { en: "Disabled", de: "Deaktiviert" },
  source_disabled_key: {
    en: "Disabled (API key required)",
    de: "Deaktiviert (API-Schlüssel erforderlich)",
  },
  source_column: { en: "Source", de: "Quelle" },
  freshness_column: { en: "Freshness", de: "Aktualität" },
  breaker_column: { en: "Breaker", de: "Schutzschalter" },
  retry_column: { en: "Retry in", de: "Erneut in" },
  last_success_column: { en: "Last success", de: "Letzter Erfolg" },
  ingestion_on: {
    en: "Background ingestion is on",
    de: "Hintergrund-Erfassung ist aktiv",
  },
  ingestion_off: {
    en: "Background ingestion is off; sources update only when imported.",
    de: "Hintergrund-Erfassung ist inaktiv; Quellen werden nur bei Import aktualisiert.",
  },
  source_unavailable: {
    en: "Source status unavailable.",
    de: "Quellenstatus nicht verfügbar.",
  },
  source_loading: {
    en: "Loading source status…",
    de: "Quellenstatus wird geladen…",
  },
} as const;

export type LabelKey = keyof typeof labels;

export function t(locale: Locale, key: LabelKey): string {
  return labels[key][locale];
}

export function readLocale(): Locale {
  try {
    const stored = window.localStorage.getItem(STORAGE_KEY);
    if (stored === "de" || stored === "en") return stored;
  } catch {
    // Storage may be disabled in a hardened browser.
  }
  return "en";
}

export function saveLocale(locale: Locale): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, locale);
  } catch {
    // Ignore storage failures; the language still applies for this session.
  }
}

export const LocaleContext = createContext<Locale>("en");

export function useT(): (key: LabelKey) => string {
  const locale = useContext(LocaleContext);
  return useCallback((key: LabelKey) => t(locale, key), [locale]);
}
