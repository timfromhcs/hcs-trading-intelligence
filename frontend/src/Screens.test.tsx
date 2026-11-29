import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import type { Capabilities, SystemStatus } from "./api";
import { LocaleContext } from "./i18n";
import { Overview, Settings } from "./Screens";
import { stubFetch } from "./test-utils";

const status: SystemStatus = {
  mode: "PAPER",
  execution_available: false,
  network_enabled: false,
};
const capabilities: Capabilities = {
  api: false,
  market_data: false,
  portfolio: false,
  paper_orders: false,
  live_orders: false,
  mcp: false,
};

describe("Overview browser runtime", () => {
  it("shows WebGPU and WebAssembly state without authorizing actions", () => {
    vi.stubGlobal("navigator", { gpu: {} });
    vi.stubGlobal("WebAssembly", { validate: () => true });
    render(<Overview status={status} capabilities={capabilities} />);
    expect(
      screen.getByRole("heading", { name: "Browser runtime" }),
    ).toBeInTheDocument();
    expect(screen.getByText("WebGPU")).toBeInTheDocument();
    expect(screen.getByText("WebAssembly")).toBeInTheDocument();
    expect(
      screen.getByText(/never authorize an order/i),
    ).toBeInTheDocument();
  });

  it("shows German browser runtime labels when the locale is de", () => {
    vi.stubGlobal("navigator", { gpu: {} });
    vi.stubGlobal("WebAssembly", { validate: () => true });
    render(
      <LocaleContext.Provider value="de">
        <Overview status={status} capabilities={capabilities} />
      </LocaleContext.Provider>,
    );
    expect(
      screen.getByRole("heading", { name: "Browser-Laufzeitumgebung" }),
    ).toBeInTheDocument();
    expect(screen.getByText("WebGPU")).toBeInTheDocument();
    expect(screen.getByText("WebAssembly")).toBeInTheDocument();
    expect(screen.getByText("SharedArrayBuffer")).toBeInTheDocument();
    expect(screen.getByText(/Nur informativ/)).toBeInTheDocument();
    expect(
      screen.getByText(/autorisieren niemals einen Auftrag/),
    ).toBeInTheDocument();
  });
});

describe("Overview capability labels", () => {
  it("shows German capability labels when the locale is de", () => {
    render(
      <LocaleContext.Provider value="de">
        <Overview status={status} capabilities={capabilities} />
      </LocaleContext.Provider>,
    );
    expect(screen.getByText("Lokale API")).toBeInTheDocument();
    expect(screen.getByText("Marktdaten")).toBeInTheDocument();
    expect(screen.getByText("Papier-Portfolio")).toBeInTheDocument();
    expect(screen.getByText("Papier-Aufträge")).toBeInTheDocument();
    expect(screen.getByText("Live-Aufträge")).toBeInTheDocument();
    expect(screen.getByText("MCP")).toBeInTheDocument();
  });

  it("shows German panel headings when the locale is de", () => {
    render(
      <LocaleContext.Provider value="de">
        <Overview status={status} capabilities={capabilities} />
      </LocaleContext.Provider>,
    );
    expect(
      screen.getByRole("heading", { name: "Eigenkapital und Drawdown" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Fähigkeiten" }),
    ).toBeInTheDocument();
  });
});

describe("Settings translation coverage", () => {
  it("states in German that only navigation and status labels are translated", async () => {
    stubFetch({
      "/api/v1/system/config": {
        host: "127.0.0.1",
        port: 8787,
        default_mode: "PAPER",
      },
    });
    render(
      <LocaleContext.Provider value="de">
        <Settings />
      </LocaleContext.Provider>,
    );
    expect(
      await screen.findByText(/Nur Navigation und Statuslabels sind übersetzt/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Berichte bleiben auf Englisch/)).toBeInTheDocument();
  });
});
