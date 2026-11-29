import { useEffect, useState } from "react";
import { getJson, requestSignal } from "./api";
import { useT, type LabelKey } from "./i18n";

type Quality = "FRESH" | "DEGRADED" | "STALE" | "MISSING" | "INVALID";

export interface SourceStatus {
  source_id: string;
  kind: string;
  quality: Quality;
  last_success: string | null;
  last_error: string | null;
  consecutive_failures: number;
  enabled: boolean;
  requires_api_key: boolean;
  breaker_state: "CLOSED" | "OPEN" | "HALF_OPEN";
  retry_in_seconds: number | null;
}

interface DataSourcesBody {
  ingestion_enabled: boolean;
  ingestion_mode: string | null;
  sources: SourceStatus[];
}

const labels: Record<Quality, LabelKey> = {
  FRESH: "quality_fresh",
  DEGRADED: "quality_degraded",
  STALE: "quality_stale",
  MISSING: "quality_missing",
  INVALID: "quality_invalid",
};

/** Market data in these states cannot authorize new orders (AGENTS.md 4.2/7.1). */
const orderBlockingQuality = new Set<Quality>(["STALE", "MISSING", "INVALID"]);

function blockingSources(sources: SourceStatus[]): string[] {
  return sources
    .filter(
      (s) =>
        s.enabled &&
        s.kind === "market" &&
        (orderBlockingQuality.has(s.quality) || s.breaker_state === "OPEN"),
    )
    .map((s) => s.source_id);
}

function describe(source: SourceStatus, translate: (key: LabelKey) => string): string {
  if (!source.enabled) {
    return source.requires_api_key
      ? translate("source_disabled_key")
      : translate("source_disabled");
  }
  return translate(labels[source.quality]);
}

export function DataSources() {
  const translate = useT();
  const [data, setData] = useState<DataSourcesBody | null>(null);
  const [error, setError] = useState(false);
  const blocked = data === null ? [] : blockingSources(data.sources);

  useEffect(() => {
    const controller = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;

    async function refresh() {
      try {
        const next = await getJson<DataSourcesBody>(
          "/api/v1/data/sources",
          requestSignal(controller, 8000),
        );
        if (!controller.signal.aborted) {
          setData(next);
          setError(false);
        }
      } catch {
        if (!controller.signal.aborted) setError(true);
      } finally {
        if (!controller.signal.aborted) retry = setTimeout(refresh, 15_000);
      }
    }

    void refresh();
    return () => {
      controller.abort();
      clearTimeout(retry);
    };
  }, []);

  return (
    <section className="panel" aria-labelledby="sources-heading">
      <h2 id="sources-heading">{translate("data_sources_heading")}</h2>
      <div role="status">
        {error && <p className="quote-warning">{translate("source_unavailable")}</p>}
        {!error && data === null && <p>{translate("source_loading")}</p>}
        {!error && data !== null && (
          <p className="muted">
            {data.ingestion_enabled
              ? `${translate("ingestion_on")} (${data.ingestion_mode}).`
              : translate("ingestion_off")}
          </p>
        )}
      </div>
      {!error && blocked.length > 0 && (
        <p role="alert" className="quote-warning">
          {translate("stale_market_banner")} {translate("stale_market_sources")}{" "}
          {blocked.join(", ")}.
        </p>
      )}
      {!error && data !== null && (
        <table>
          <thead>
            <tr>
              <th scope="col">{translate("source_column")}</th>
              <th scope="col">{translate("freshness_column")}</th>
              <th scope="col">{translate("breaker_column")}</th>
              <th scope="col">{translate("retry_column")}</th>
              <th scope="col">{translate("last_success_column")}</th>
            </tr>
          </thead>
          <tbody>
            {data.sources.map((s) => (
              <tr key={s.source_id}>
                <th scope="row">{s.source_id}</th>
                <td className={s.quality === "FRESH" ? "available" : "quote-warning"}>
                  {describe(s, translate)}
                  {s.last_error && s.enabled && <> · {s.last_error}</>}
                </td>
                <td>{s.breaker_state}</td>
                <td>{s.retry_in_seconds === null ? "-" : `${Math.ceil(s.retry_in_seconds)} s`}</td>
                <td>
                  {s.last_success === null ? (
                    "-"
                  ) : (
                    <time dateTime={s.last_success}>{new Date(s.last_success).toLocaleString()}</time>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
