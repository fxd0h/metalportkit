// metalportkit hooks for OpenCode 2. Written by `metalportkit setup` from agent/hooks/opencode-plugin.js; `metalportkit setup --remove` takes it out.
// It only passes the shell command, or the start of a session, to dispatch.py: the rules are there and in ~/.metalportkit-agent/hooks.json.
import { spawn } from "node:child_process"

const COMMAND = @COMMAND@

function hook(event, input) {
  return new Promise((done) => {
    let out = "", err = "", over = false
    const end = (code) => { if (!over) { over = true; clearTimeout(timer); done({ code, out, err }) } }
    const p = spawn(COMMAND[0], [...COMMAND.slice(1), event], { stdio: ["pipe", "pipe", "pipe"] })
    const timer = setTimeout(() => { p.kill(); end(-1) }, 90000)
    p.stdout.on("data", (d) => { out += d })
    p.stderr.on("data", (d) => { err += d })
    p.on("error", () => end(-1))
    p.on("close", end)
    p.stdin.on("error", () => {})
    p.stdin.end(JSON.stringify(input))
  })
}

export default {
  id: "metalportkit",
  async setup(ctx) {
    const cwd = ctx.location?.directory
    let notice
    await ctx.tool.hook("execute.before", async (event) => {
      const command = event.input?.command
      if ((event.tool !== "shell" && event.tool !== "bash") || typeof command !== "string") return
      const r = await hook("pre-tool", { command, cwd: event.input.workdir ?? cwd })
      if (r.code === 2) throw new Error(r.err.trim()) // OpenCode gives the text to the model and does not run the command
    })
    await ctx.session.hook("context", async (event) => {
      notice ??= hook("session-start", { cwd })
      const r = await notice
      if (r.code === 0 && r.out.trim()) event.system.push({ type: "text", text: r.out.trim() })
    })
  },
}
