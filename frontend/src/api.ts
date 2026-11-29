/** Shared helpers for talking to the local REST API (UI boundary only). */

import type { components } from "./api-types";

export function requestSignal(controller: AbortController, timeoutMs = 5000): AbortSignal {
  const timeout = AbortSignal.timeout(timeoutMs);
  if (typeof AbortSignal.any === "function") {
    return AbortSignal.any([controller.signal, timeout]);
  }
  return controller.signal;
}

export async function getJson<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal, cache: "no-store" });
  if (!response.ok) throw new Error(`Request failed: ${response.status}`);
  return (await response.json()) as T;
}

export async function postJson<T>(path: string): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
  });
  if (!response.ok) throw new Error(`Request failed: ${response.status}`);
  return (await response.json()) as T;
}

export type Mode = components["schemas"]["SystemMode"];

export type SystemStatus = Pick<
  components["schemas"]["Status"],
  "mode" | "execution_available" | "network_enabled"
>;

/** The UI consumes a subset of the generated capabilities schema. */
export type Capabilities = Pick<
  components["schemas"]["SystemCapabilities"],
  "api" | "market_data" | "portfolio" | "paper_orders" | "live_orders" | "mcp"
> & { wallet_snapshots?: boolean };

export interface RiskStatus {
  paused: boolean;
  changed_at: string | null;
}
