import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";
import { Type } from "typebox";
import { createHash, randomUUID } from "node:crypto";
import { createReadStream, existsSync, mkdirSync, readFileSync, realpathSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";

const CONTROL = ".herdr-video-factory";
const WORKER_FLAG = "herdr-video-factory-worker";
const DEFAULT_MODEL = "openrouter/deepseek/deepseek-v4.1-flash-1214";
const HARD_MAX_ACTIVE = 16;
const OPEN = ["launching", "running", "prepared", "ready", "cancelling"];
const TERMINAL = ["accepted", "revision", "failed", "cancelled"];
const ARTIFACT_KINDS = ["deliverable", "report", "evidence"] as const;
const WORKER_EXCLUDED_TOOLS = [
  "agent",
  "agent_control",
  "herdr_dispatch",
  "herdr_prepare",
  "herdr_status",
  "herdr_decide",
  "factory_dispatch",
  "factory_status",
  "factory_decide",
].join(",");

type ArtifactKind = typeof ARTIFACT_KINDS[number];
type JobKind = "work" | "scout";
type Artifact = { path: string; kind: ArtifactKind; bytes: number; sha256: string };
type Result = { outcome: "success" | "failed" | "blocked"; summary: string; costUsd: number | null; artifacts: Artifact[] };
type Job = {
  id: string; owner: string; task: string; revision: number; name: string;
  kind: JobKind; state: string; worker: string | null; worker_pid: number | null; terminal: string | null;
  paths: string; deps: string; result: string | null; reason: string | null;
  created: number; changed: number; cleaned: number; seen: number;
};
type Terminal = { address: string; name?: string; state: string; status?: string };
type LimitsConfig = { maxActive: number; maxWork?: number; maxScout?: number };

function store(root: string): DatabaseSync {
  mkdirSync(join(root, CONTROL), { recursive: true, mode: 0o700 });
  const db = new DatabaseSync(join(root, CONTROL, "state.sqlite"));
  db.exec(`
    PRAGMA busy_timeout = 3000;
    CREATE TABLE IF NOT EXISTS jobs (
      id TEXT PRIMARY KEY, owner TEXT NOT NULL, task TEXT NOT NULL, revision INTEGER NOT NULL,
      name TEXT NOT NULL UNIQUE, kind TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'launching',
      worker TEXT, worker_pid INTEGER, terminal TEXT, paths TEXT NOT NULL, deps TEXT NOT NULL, result TEXT, reason TEXT,
      created INTEGER NOT NULL, changed INTEGER NOT NULL, cleaned INTEGER NOT NULL DEFAULT 0,
      seen INTEGER NOT NULL DEFAULT 0, UNIQUE (owner, task, revision)
    );
  `);
  return db;
}

function readLimits(root: string): LimitsConfig {
  const cfgPath = join(root, CONTROL, "config.json");
  if (!existsSync(cfgPath)) return { maxActive: HARD_MAX_ACTIVE };
  try {
    const raw = JSON.parse(readFileSync(cfgPath, "utf8")) as Record<string, unknown>;
    const clamp = (value: unknown): number | undefined => {
      if (typeof value !== "number" || !Number.isInteger(value) || value < 1) return undefined;
      return Math.min(HARD_MAX_ACTIVE, value);
    };
    return {
      maxActive: clamp(raw.maxActive) ?? HARD_MAX_ACTIVE,
      maxWork: clamp(raw.maxWork),
      maxScout: clamp(raw.maxScout),
    };
  } catch {
    return { maxActive: HARD_MAX_ACTIVE };
  }
}

function get(db: DatabaseSync, id: string): Job | undefined {
  return db.prepare("SELECT * FROM jobs WHERE id = ?").get(id) as Job | undefined;
}

function owned(db: DatabaseSync, owner: string, id: string): Job {
  const job = get(db, id);
  if (job?.owner !== owner) throw new Error("Attempt does not belong to this Pi session.");
  return job;
}

function transition(db: DatabaseSync, job: Job, state: string, reason: string | null = null): boolean {
  return Boolean(db.prepare(
    "UPDATE jobs SET state = ?, reason = ?, changed = ?, seen = 0 WHERE id = ? AND state = ?",
  ).run(state, reason, Date.now(), job.id, job.state).changes);
}

function list(db: DatabaseSync, owner: string): Job[] {
  return db.prepare("SELECT * FROM jobs WHERE owner = ? ORDER BY created, revision").all(owner) as Job[];
}

function json<T>(value: string): T {
  return JSON.parse(value) as T;
}

function localPath(path: string): string {
  if (!path || path.startsWith("/") || path.includes("\\") ||
      path.replace(/\/$/, "").split("/").some((part) => !part || part === "." || part === "..")) {
    throw new Error(`Expected a project-relative path: ${path}`);
  }
  return path;
}

function includesPath(scope: string, path: string): boolean {
  return scope.replace(/\/$/, "") === path.replace(/\/$/, "") ||
    (scope.endsWith("/") && path.startsWith(scope));
}

function overlaps(first: string, second: string): boolean {
  const key = (path: string) => {
    const normalized = path.replace(/\/$/, "").normalize("NFC");
    return process.platform === "darwin" ? normalized.toLowerCase() : normalized;
  };
  const a = key(first);
  const b = key(second);
  return a === b || a.startsWith(b + "/") || b.startsWith(a + "/");
}

function reserve(
  db: DatabaseSync,
  root: string,
  owner: string,
  task: { task: string; revision: number; kind: JobKind; writePaths: string[]; dependencies: string[] },
): { job: Job; created: boolean } {
  const limits = readLimits(root);
  db.exec("BEGIN IMMEDIATE");
  try {
    const jobs = list(db, owner);
    const previous = jobs.filter((job) => job.task === task.task).at(-1);
    const existing = jobs.find((job) => job.task === task.task && job.revision === task.revision);
    if (existing) {
      db.exec("COMMIT");
      return { job: existing, created: false };
    }
    if (task.revision !== (previous?.revision ?? 0) + 1 ||
        (previous && !TERMINAL.includes(previous.state))) {
      throw new Error("Use revision 1 for a new task, or the next revision after a closed attempt.");
    }
    if (task.dependencies.includes(task.task)) throw new Error("A task cannot depend on itself.");
    const parents = task.dependencies.map((dependency) => {
      const latest = jobs.filter((job) => job.task === dependency).at(-1);
      if (latest?.state !== "accepted") throw new Error(`Dependency has not passed QA: ${dependency}`);
      return latest.id;
    });
    const active = db.prepare(
      "SELECT * FROM jobs WHERE state IN ('launching','running','prepared','ready','cancelling')",
    ).all() as Job[];
    if (active.length >= limits.maxActive) {
      throw new Error(`${limits.maxActive} factory attempts already hold slots (hard ceiling ${HARD_MAX_ACTIVE}).`);
    }
    if (task.kind === "work" && limits.maxWork !== undefined &&
        active.filter((job) => job.kind === "work").length >= limits.maxWork) {
      throw new Error(`${limits.maxWork} work attempts already hold slots (config.json maxWork).`);
    }
    if (task.kind === "scout" && limits.maxScout !== undefined &&
        active.filter((job) => job.kind === "scout").length >= limits.maxScout) {
      throw new Error(`${limits.maxScout} scout attempts already hold slots (config.json maxScout).`);
    }
    const paths = task.writePaths.map(localPath);
    if (task.kind === "work" && !paths.length) {
      throw new Error("Work attempts must declare at least one writePath.");
    }
    if (task.kind === "scout" && paths.length) {
      throw new Error("Scouts have read-only project access under the contract.");
    }
    if (paths.some((path) => includesPath(CONTROL + "/", path))) {
      throw new Error("The control directory is reserved for the runtime.");
    }
    const matches = (held: string[]) => held.some((path) => paths.some((target) => overlaps(path, target)));
    const inputPaths = parents.flatMap((id) => json<string[]>(get(db, id)!.paths));
    if (active.some((job) => json<string[]>(job.paths).some((path) => inputPaths.some((input) => overlaps(path, input))))) {
      throw new Error("A declared dependency is being modified by another active attempt.");
    }
    const conflict = active.find((job) =>
      matches(json<string[]>(job.paths)) ||
      json<string[]>(job.deps).some((id) => matches(json<string[]>(get(db, id)!.paths))),
    );
    if (conflict) throw new Error(`A live attempt already owns overlapping output paths: ${conflict.task} r${conflict.revision}`);
    const id = randomUUID();
    const name = `hvf-${id.replaceAll("-", "").slice(0, 24)}`;
    const now = Date.now();
    db.prepare(`
      INSERT INTO jobs(id,owner,task,revision,name,kind,paths,deps,created,changed)
      VALUES (?,?,?,?,?,?,?,?,?,?)
    `).run(id, owner, task.task, task.revision, name, task.kind, JSON.stringify(paths), JSON.stringify(parents), now, now);
    const job = get(db, id)!;
    db.exec("COMMIT");
    return { job, created: true };
  } catch (error) {
    db.exec("ROLLBACK");
    throw error;
  }
}

async function inspect(root: string, path: string, kind: ArtifactKind): Promise<Artifact> {
  localPath(path);
  const absolute = resolve(root, path);
  if (relative(root, absolute) !== path || realpathSync(absolute) !== absolute) {
    throw new Error(`Artifact must be a regular project file with no symlink in its path: ${path}`);
  }
  const before = statSync(absolute);
  if (!before.isFile() || !before.size) throw new Error(`Empty or invalid artifact: ${path}`);
  const hash = createHash("sha256");
  for await (const chunk of createReadStream(absolute)) hash.update(chunk);
  const after = statSync(absolute);
  if (before.ino !== after.ino || before.size !== after.size ||
      before.mtimeMs !== after.mtimeMs || before.ctimeMs !== after.ctimeMs) {
    throw new Error(`Artifact changed while reading: ${path}`);
  }
  return { path, kind, bytes: after.size, sha256: hash.digest("hex") };
}

async function validate(root: string, job: Job): Promise<Result> {
  if (!job.result) throw new Error("No prepared result.");
  const result = json<Result>(job.result);
  if (result.outcome !== "success") throw new Error("Attempt did not submit a successful result.");
  for (const artifact of result.artifacts) {
    const actual = await inspect(root, artifact.path, artifact.kind);
    if (actual.bytes !== artifact.bytes || actual.sha256 !== artifact.sha256) {
      throw new Error(`Artifact changed after preparation: ${artifact.path}`);
    }
  }
  return result;
}

function evidenceDir(id: string): string {
  return `${CONTROL}/${id}/evidence`;
}

function reportDir(id: string): string {
  return `${CONTROL}/${id}/report`;
}

function latestAssistant(ctx: ExtensionContext) {
  for (const entry of ctx.sessionManager.getBranch().slice().reverse()) {
    if (entry.type === "message" && entry.message.role === "assistant") {
      return entry.message;
    }
  }
  return undefined;
}

function workerLogs(root: string, owner: string): string {
  return join(root, "logs", "workers", owner);
}

function deadLocalWorker(pid: number | null): boolean {
  if (!pid) return false;
  try {
    process.kill(pid, 0);
    return false;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === "ESRCH";
  }
}

function details(job: Job, terminals: Terminal[] = [], compact = false) {
  const parsedResult = job.result ? json<Result>(job.result) : undefined;
  if (compact && TERMINAL.includes(job.state) && job.seen) {
    return {
      id: job.id, task: job.task, revision: job.revision, kind: job.kind, state: job.state,
      ...(parsedResult?.costUsd != null ? { costUsd: parsedResult.costUsd } : {}),
    };
  }
  const terminal = terminals.find((item) => item.name === job.name);
  const ageSeconds = Math.floor((Date.now() - job.changed) / 1000);
  return {
    id: job.id, task: job.task, revision: job.revision, kind: job.kind, state: job.state, reason: job.reason,
    terminal: terminal?.address ?? job.terminal, terminalName: job.name, terminalStatus: terminal?.status,
    ageSeconds,
    attention: job.state === "cancelling" && ageSeconds >= 30 ? "Waiting for proof the worker stopped" :
      job.state === "launching" && ageSeconds >= 30 ? "Worker startup not confirmed" :
      ["running", "prepared"].includes(job.state) && ageSeconds >= 480 ?
        "Eight minutes in this phase. Check tool progress before cancelling." : undefined,
    ...(job.state === "ready" && parsedResult ? { result: parsedResult } : {}),
    ...(job.state !== "ready" && parsedResult?.costUsd != null ? { costUsd: parsedResult.costUsd } : {}),
  };
}

function reply(value: unknown) {
  return { content: [{ type: "text" as const, text: JSON.stringify(value) }], details: value };
}

export default function herdrVideoFactory(pi: ExtensionAPI) {
  pi.registerFlag(WORKER_FLAG, { description: "Herdr Video Factory attempt UUID", type: "string" });
  let db: DatabaseSync | undefined;
  let root = "";
  let owner = "";
  let workerId: string | undefined;
  let workerStarted = false;
  let timer: ReturnType<typeof setInterval> | undefined;
  let generation = 0;
  let scanning = false;
  let terminals: Terminal[] = [];
  const wakeTimes = new Map<string, number>();

  function open(ctx: ExtensionContext): DatabaseSync {
    root = realpathSync(ctx.cwd);
    owner = ctx.sessionManager.getSessionId();
    return db ??= store(root);
  }

  async function reconcile(ctx: ExtensionContext, wake: boolean) {
    if (!db || workerId || scanning) return;
    scanning = true;
    const epoch = generation;
    try {
      let jobs = list(db, owner);
      if (jobs.some((job) => OPEN.includes(job.state) || !job.cleaned)) {
        const probe = await pi.exec("hc", ["ls", "--all", "--json"], { timeout: 5000 });
        if (epoch !== generation || !db) return;
        if (probe.code === 0) {
          terminals = json<{ terminals: Terminal[] }>(probe.stdout).terminals;
          for (const old of jobs) {
            const terminal = terminals.find((item) => item.name === old.name);
            const job = get(db, old.id);
            if (!job) continue;
            if (!terminal) {
              if (deadLocalWorker(job.worker_pid)) {
                if (job.state === "cancelling") transition(db, job, "cancelled", job.reason);
                else if (["launching", "running", "prepared"].includes(job.state)) {
                  transition(db, job, "failed", "Local Pi process disappeared before completion.");
                }
                if (get(db, job.id)?.state !== "ready") {
                  db.prepare("UPDATE jobs SET cleaned = 1 WHERE id = ?").run(job.id);
                }
              }
              continue;
            }
            if (!job.terminal) db.prepare("UPDATE jobs SET terminal = ? WHERE id = ?").run(terminal.address, job.id);
            if (terminal.state === "finished") {
              if (job.state === "cancelling") transition(db, job, "cancelled", job.reason);
              else if (["launching", "running", "prepared"].includes(job.state)) {
                transition(db, job, "failed", "Herdr confirmed exit before Pi acknowledged completion.");
              }
            } else if (terminal.state === "live" && (job.state === "cancelling" || TERMINAL.includes(job.state))) {
              await pi.exec("hc", ["kill", terminal.address], { timeout: 5000 });
              if (epoch !== generation || !db) return;
            }
            if (terminal.state === "finished" && !job.cleaned && get(db, job.id)?.state !== "ready") {
              const removed = await pi.exec("hc", ["rm", terminal.address], { timeout: 5000 });
              if (epoch !== generation || !db) return;
              if (removed.code === 0) db.prepare("UPDATE jobs SET cleaned = 1 WHERE id = ?").run(job.id);
            }
          }
          jobs = list(db, owner);
        }
      }
      if (epoch !== generation || !db || !wake || !ctx.isIdle() || ctx.hasPendingMessages()) return;
      const now = Date.now();
      const changes = jobs.flatMap((job) => {
        const view = details(job, terminals);
        const result = !job.seen && ["ready", "failed", "cancelled"].includes(job.state);
        const issue = view.attention ||
          (OPEN.includes(job.state) && job.state !== "ready" &&
           ["blocked", "error"].includes(view.terminalStatus ?? "") ? view.terminalStatus : undefined);
        const key = `${job.id}:${job.state}:${result ? "result" : issue}`;
        const last = wakeTimes.get(key);
        return (result && (last === undefined || now - last >= 60_000)) || (issue && last === undefined) ?
          [{ job, key }] : [];
      });
      if (!changes.length) return;
      for (const { key } of changes) wakeTimes.set(key, now);
      pi.sendMessage({
        customType: "herdr-video-factory-update",
        content: "Herdr Video Factory has task updates. Call factory_status before deciding or starting dependent work.",
        display: true,
        details: { tasks: changes.map(({ job }) => ({ task: job.task, revision: job.revision, state: job.state })) },
      }, { triggerTurn: true, deliverAs: "followUp" });
    } finally {
      if (epoch === generation) scanning = false;
    }
  }

  function monitor(ctx: ExtensionContext) {
    if (timer || workerId || ctx.mode !== "tui") return;
    timer = setInterval(() => {
      void reconcile(ctx, true).catch(() => { /* A failed observation is retried on the next tick. */ });
    }, 7000);
    timer.unref();
  }

  pi.on("session_start", (_event, ctx) => {
    const flag = pi.getFlag(WORKER_FLAG);
    if (typeof flag === "string" && flag) {
      workerId = flag;
      const state = open(ctx);
      const job = get(state, flag);
      if (!job) throw new Error("Unknown Herdr Video Factory attempt.");
      if (!state.prepare("UPDATE jobs SET worker = ?, worker_pid = ?, changed = ? WHERE id = ? AND state = 'launching' AND worker IS NULL")
        .run(owner, process.pid, Date.now(), flag).changes && job.worker !== owner) {
        throw new Error("Herdr Video Factory attempt already belongs to another worker or is closed.");
      }
    } else if (existsSync(join(ctx.cwd, CONTROL, "state.sqlite"))) {
      const state = open(ctx);
      state.prepare("UPDATE jobs SET seen = 0 WHERE owner = ? AND state = 'ready'").run(owner);
      monitor(ctx);
    }
  });

  pi.on("session_shutdown", () => {
    generation++;
    if (timer) clearInterval(timer);
    timer = undefined;
    db?.close();
    db = undefined;
    workerId = undefined;
    workerStarted = false;
    scanning = false;
    terminals = [];
    wakeTimes.clear();
  });

  pi.on("agent_start", () => {
    if (!db || !workerId || workerStarted) return;
    const job = get(db, workerId);
    if (job?.worker === owner && job.state === "launching") {
      workerStarted = transition(db, job, "running");
    }
  });

  pi.on("agent_settled", (event, ctx) => {
    if (!db || !workerId || !workerStarted) return;
    const job = get(db, workerId);
    if (!job || job.worker !== owner || !["running", "prepared"].includes(job.state)) return;
    if (event.aborted || latestAssistant(ctx)?.stopReason !== "stop") {
      transition(db, job, "failed", event.aborted ? "Pi turn aborted." : "Pi run ended without a normal final response.");
      return;
    }
    if (job.state !== "prepared" || !job.result) {
      transition(db, job, "failed", "Pi settled without calling factory_prepare.");
      return;
    }
    const result = json<Result>(job.result);
    if (result.outcome === "success") transition(db, job, "ready");
    else transition(db, job, "failed", `${result.outcome}: ${result.summary}`);
  });

  pi.on("tool_call", (event, ctx) => {
    if (!workerId) return;
    const job = db && get(db, workerId);
    if (!job || job.worker !== owner || job.state !== "running") {
      return { block: true, reason: "This attempt is sealed or closed. Finish with a short text response." };
    }
    if (event.toolName === "factory_prepare" &&
        latestAssistant(ctx)?.content.filter((block) => block.type === "toolCall").length !== 1) {
      return { block: true, reason: "Call factory_prepare alone, after all other tools and writers have finished." };
    }
  });

  pi.registerTool({
    name: "factory_dispatch", label: "Dispatch Factory worker",
    description: "Start one tracked interactive Pi worker for a Herdr Video Factory task (hard ceiling: 16 active attempts).",
    parameters: Type.Object({
      task: Type.String({ pattern: "^[a-z][a-z0-9_-]{0,47}$" }),
      revision: Type.Integer({ minimum: 1 }),
      kind: Type.Union([Type.Literal("work"), Type.Literal("scout")]),
      model: Type.Optional(Type.String({ pattern: "^[^/\\s]+/[^\\s]+$" })),
      brief: Type.String({ pattern: "^[^/].*\\.md$" }),
      writePaths: Type.Array(Type.String()),
      dependencies: Type.Array(Type.String()),
      space: Type.Optional(Type.String()),
      thinking: Type.Optional(Type.Union([
        Type.Literal("off"),
        Type.Literal("minimal"),
        Type.Literal("low"),
        Type.Literal("medium"),
        Type.Literal("high"),
        Type.Literal("xhigh"),
        Type.Literal("max"),
      ])),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      if (workerId) throw new Error("Workers cannot dispatch nested agents.");
      const state = open(ctx);
      monitor(ctx);
      localPath(params.brief);
      const brief = resolve(root, params.brief);
      if (realpathSync(brief) !== brief || !statSync(brief).isFile()) throw new Error("Invalid worker brief.");
      const { job, created } = reserve(state, root, owner, params);
      if (!created) return reply(details(job, terminals));
      const session = join(workerLogs(root, owner), job.id);
      mkdirSync(session, { recursive: true, mode: 0o700 });
      mkdirSync(join(root, evidenceDir(job.id)), { recursive: true });
      mkdirSync(join(root, reportDir(job.id)), { recursive: true });
      const args = ["run", "--bg", "--json", "--no-notify", "--name", job.name, "--cwd", root];
      if (params.space) args.push("--label", `herdr.space=${params.space}`);
      const prompt = [
        `Read @${params.brief} and perform assignment ${params.task} r${params.revision} (${job.id}).`,
        `Allowed project write paths: ${params.writePaths.join(", ") || "none (read-only scout)"}.`,
        `Your Pi session logs are in ${session}. Run the brief's cost command (if specified) before preparing.`,
        `Put fresh evidence files (frames, contact sheets, logs, probes) in ${evidenceDir(job.id)} and reports in ${reportDir(job.id)}. Use foreground commands and await all rendering, encoding, and writing subprocesses.`,
        "When all work and self-QA are complete, call factory_prepare alone with outcome, summary (<=800 chars), costUsd, and artifacts. Then finish with a short text response. Do not edit files, launch jobs, or call tools after preparation.",
      ].join("\n");
      const launch = await pi.exec("hc", [
        ...args, "--", "pi", "--approve", "--model", params.model ?? DEFAULT_MODEL, "--thinking", params.thinking ?? "high",
        "--session-dir", session, "--exclude-tools", WORKER_EXCLUDED_TOOLS, "--name", `${params.task} r${params.revision}`,
        `--${WORKER_FLAG}`, job.id, prompt,
      ], { timeout: 15000 });
      if (launch.code === 0) {
        try {
          const terminal = json<{ address?: string }>(launch.stdout.trim()).address;
          if (terminal) state.prepare("UPDATE jobs SET terminal = ? WHERE id = ?").run(terminal, job.id);
        } catch {
          // An uncertain launch is reconciled by its unique Herdr name.
        }
      } else {
        state.prepare("UPDATE jobs SET reason = ? WHERE id = ? AND state = 'launching'")
          .run("Herdr launch was not confirmed. Inspect the unique terminal before retrying.", job.id);
      }
      return reply(details(get(state, job.id)!, terminals));
    },
  });

  pi.registerTool({
    name: "factory_prepare", label: "Prepare Factory result",
    description: "Seal this worker attempt's final payload after all artifact writes and self-QA.",
    parameters: Type.Object({
      outcome: Type.Union([Type.Literal("success"), Type.Literal("failed"), Type.Literal("blocked")]),
      summary: Type.String({ minLength: 1, maxLength: 800 }),
      costUsd: Type.Union([Type.Number({ minimum: 0 }), Type.Null()]),
      artifacts: Type.Array(Type.Object({
        path: Type.String(),
        kind: Type.Union([Type.Literal("deliverable"), Type.Literal("report"), Type.Literal("evidence")]),
      })),
    }),
    async execute(_id, params) {
      if (!db || !workerId) throw new Error("Only a registered worker may prepare a result.");
      const state = db;
      const job = get(state, workerId);
      if (!job || job.worker !== owner || job.state !== "running") throw new Error("Attempt is not open for preparation.");
      if (new Set(params.artifacts.map((item) => item.path)).size !== params.artifacts.length) {
        throw new Error("Artifact paths must be unique.");
      }
      const paths = json<string[]>(job.paths);
      if (params.outcome === "success" && paths.length &&
          !params.artifacts.some((item) => item.kind === "deliverable")) {
        throw new Error("List at least one produced project file as a deliverable.");
      }
      const artifacts: Artifact[] = [];
      for (const item of params.artifacts) {
        if (item.kind === "report") {
          if (!includesPath(reportDir(job.id) + "/", item.path)) {
            throw new Error(`Expected report inside ${reportDir(job.id)}/: ${item.path}`);
          }
        } else if (item.kind === "evidence") {
          if (!includesPath(evidenceDir(job.id) + "/", item.path)) {
            throw new Error(`Expected evidence inside ${evidenceDir(job.id)}/: ${item.path}`);
          }
        } else if (!paths.some((path) => includesPath(path, item.path))) {
          throw new Error(`Deliverable is outside this attempt's declared write paths: ${item.path}`);
        }
        artifacts.push(await inspect(root, item.path, item.kind));
      }
      const result: Result = { outcome: params.outcome, summary: params.summary, costUsd: params.costUsd, artifacts };
      if (!state.prepare("UPDATE jobs SET result = ?, state = 'prepared', changed = ? WHERE id = ? AND state = 'running'")
        .run(JSON.stringify(result), Date.now(), job.id).changes) {
        throw new Error("Attempt was closed while preparing its result.");
      }
      return reply({ state: "prepared", next: "Write a brief final response and end this Pi run." });
    },
  });

  pi.registerTool({
    name: "factory_status", label: "Check Factory tasks",
    description: "Reconcile tracked Factory attempts. Only ready attempts expose results for QA. Closed seen attempts are summarized compactly unless verbose=true.",
    parameters: Type.Object({ verbose: Type.Optional(Type.Boolean()) }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      if (workerId) throw new Error("Only the orchestrator can review jobs.");
      const state = open(ctx);
      monitor(ctx);
      await reconcile(ctx, false);
      const jobs = list(state, owner);
      const visible = [];
      for (const job of jobs) {
        if (job.state === "ready") {
          try { await validate(root, job); }
          catch (error) {
            transition(state, job, "failed", String(error));
            visible.push(details(get(state, job.id)!, terminals));
            continue;
          }
        }
        visible.push(details(job, terminals, !params.verbose));
        state.prepare("UPDATE jobs SET seen = 1 WHERE id = ? AND state = ?").run(job.id, job.state);
      }
      const limits = readLimits(root);
      const activeCount = (state.prepare(
        "SELECT COUNT(*) AS count FROM jobs WHERE state IN ('launching','running','prepared','ready','cancelling')",
      ).get() as { count: number }).count;
      const workersDir = workerLogs(root, owner);
      mkdirSync(workersDir, { recursive: true, mode: 0o700 });
      return reply({ workersDir, activeSlots: activeCount, maxActive: limits.maxActive, hardMaxActive: HARD_MAX_ACTIVE, jobs: visible });
    },
  });

  pi.registerTool({
    name: "factory_decide", label: "Decide Factory task",
    description: "Accept or request a revision of a ready result, or cancel an active attempt.",
    parameters: Type.Object({
      id: Type.String(),
      decision: Type.Union([Type.Literal("accept"), Type.Literal("revise"), Type.Literal("cancel")]),
      reason: Type.String({ minLength: 1, maxLength: 800 }),
    }),
    async execute(_id, params, _signal, _onUpdate, ctx) {
      if (workerId) throw new Error("Only the orchestrator can decide jobs.");
      const state = open(ctx);
      const job = owned(state, owner, params.id);
      const next = { accept: "accepted", revise: "revision", cancel: "cancelling" }[params.decision];
      if (job.state === next || (params.decision === "cancel" && job.state === "cancelled")) {
        return reply(details(job, terminals));
      }
      if (params.decision === "cancel") {
        if (!OPEN.includes(job.state)) throw new Error("Attempt is already closed.");
        if (job.state === "launching" && !job.worker) {
          const cancelled = state.prepare(
            "UPDATE jobs SET state = 'cancelled', reason = ?, changed = ?, seen = 0 WHERE id = ? AND state = 'launching' AND worker IS NULL",
          ).run(params.reason, Date.now(), job.id);
          if (!cancelled.changes) throw new Error("Worker just started. Retry cancellation after factory_status.");
          await reconcile(ctx, false);
          return reply(details(get(state, job.id)!, terminals));
        }
      } else {
        if (job.state !== "ready") throw new Error("The worker has not finished with a valid result.");
        if (!job.seen) throw new Error("Call factory_status and review the ready result before recording a decision.");
        await validate(root, job);
      }
      if (!transition(state, job, next, params.reason)) throw new Error("Attempt state changed. Run factory_status.");
      await reconcile(ctx, false);
      return reply(details(get(state, job.id)!, terminals));
    },
  });
}
