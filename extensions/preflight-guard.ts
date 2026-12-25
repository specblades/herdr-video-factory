import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";
import { existsSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";

const PREFLIGHT_SCRIPT = join(
  process.env.PI_AGENT_DIR || join(homedir(), ".pi", "agent"),
  "skills",
  "pi-runtime-preflight",
  "scripts",
  "preflight.mjs",
);

export default function preflightGuard(pi: ExtensionAPI) {
  let checked = false;

  pi.on("session_start", (_event, ctx) => {
    if (checked || ctx.mode !== "tui") return;
    if (pi.getFlag("herdr-video-factory-worker") || pi.getFlag("blender-herdr-worker")) return;
    if (!existsSync(PREFLIGHT_SCRIPT)) return;
    checked = true;

    void pi.exec("node", [PREFLIGHT_SCRIPT, "--fix"], { timeout: 10000 })
      .then((res) => {
        if (res.code === 10) {
          ctx.ui?.notify?.("Preflight re-applied Pi runtime patches — run /reload.", "warning");
        } else if (res.code !== 0) {
          ctx.ui?.notify?.("Preflight reported a manual issue — run preflight.mjs to inspect.", "error");
        }
      })
      .catch(() => {
        // Non-fatal: startup guard should never break Pi.
      });
  });
}
