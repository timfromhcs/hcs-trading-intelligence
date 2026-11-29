import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

import { describe, expect, it } from "vitest";

describe("generated API types", () => {
  it("match the committed OpenAPI snapshot byte for byte", () => {
    const output = join(mkdtempSync(join(tmpdir(), "hcs-api-")), "api-types.ts");
    execFileSync(
      process.execPath,
      [
        resolve("node_modules/openapi-typescript/bin/cli.js"),
        "../tests/fixtures/openapi-snapshot.json",
        "-o",
        output,
      ],
      { encoding: "utf8" },
    );
    expect(readFileSync(output, "utf8")).toBe(
      readFileSync("src/api-types.ts", "utf8"),
    );
  });
});
