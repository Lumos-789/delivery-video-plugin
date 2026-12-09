import assert from "node:assert/strict";
import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { apply, inject, name, parseSkill } from "../index.js";

// What `npm pack` takes from `files`: an entry naming a directory takes everything
// below it, whatever the ignore files say; anything else is a glob.
function shipped(files, path) {
  return files.some((entry) => {
    if (entry.endsWith("/")) return path.startsWith(entry);
    const onDisk = fileURLToPath(new URL(`../${entry}`, import.meta.url));
    if (existsSync(onDisk) && statSync(onDisk).isDirectory()) {
      return path.startsWith(`${entry}/`);
    }
    const source = entry.split("*").map((part) => part.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("[^/]*");
    return new RegExp(`^${source}$`).test(path);
  });
}

function createAgent(registrations) {
  let active = true;
  const ctx = {
    inject(services, callback) {
      assert.deepEqual(services, ["skills"]);
      const disposers = [];
      callback({
        skills: {
          register(skill) {
            const registration = { skill, disposed: 0 };
            registrations.push(registration);
            const dispose = () => {
              registration.disposed += 1;
            };
            disposers.push(dispose);
            return dispose;
          },
        },
      });
      return {
        dispose() {
          if (!active) return;
          active = false;
          for (const dispose of disposers.reverse()) dispose();
        },
      };
    },
  };
  return { ctx };
}

function createHarness(agents = []) {
  const hostRegistrations = [];
  const listeners = new Map();
  const cleanups = [];
  const context = {
    skills: {
      register(skill) {
        hostRegistrations.push(skill);
      },
    },
    agents: {
      list() {
        return [...agents];
      },
    },
    on(event, listener) {
      const eventListeners = listeners.get(event) ?? [];
      eventListeners.push(listener);
      listeners.set(event, eventListeners);
      return () => {
        listeners.set(
          event,
          (listeners.get(event) ?? []).filter((item) => item !== listener),
        );
      };
    },
    effect(factory) {
      const dispose = factory();
      cleanups.push(dispose);
      return dispose;
    },
  };

  return {
    context,
    hostRegistrations,
    emit(event, payload) {
      for (const listener of listeners.get(event) ?? []) listener(payload);
    },
    dispose() {
      for (const cleanup of cleanups.reverse()) cleanup();
    },
  };
}

test("registers the packaged skill in the host and existing Agent scopes", () => {
  const agentRegistrations = [];
  const agent = createAgent(agentRegistrations);
  const harness = createHarness([agent]);

  const result = apply(harness.context);

  assert.equal(name, "delivery-video");
  assert.deepEqual(inject, ["skills", "agents"]);
  assert.equal(result, undefined);
  assert.equal(harness.hostRegistrations.length, 1);
  assert.equal(agentRegistrations.length, 1);
  assert.equal(agentRegistrations[0].skill, harness.hostRegistrations[0]);

  const registered = harness.hostRegistrations[0];
  assert.equal(registered.name, "delivery-video");
  assert.match(registered.description, /delivery\/acceptance demo videos/);
  assert.match(registered.content, /^# Delivery Video/m);
  assert.equal(registered.content.includes("\nname: delivery-video\n"), false);
  assert.equal(registered.resourceBase.kind, "directory");
  assert.match(registered.resourceBase.path, /skills\/delivery-video\/$/);
  assert.deepEqual(registered.invocation, {
    modelInvocable: true,
    userInvocable: true,
  });
});

test("mirrors the skill into new Agents and releases every registration", () => {
  const currentRegistrations = [];
  const futureRegistrations = [];
  const current = createAgent(currentRegistrations);
  const future = createAgent(futureRegistrations);
  const harness = createHarness([current]);

  apply(harness.context);
  harness.emit("agent/created", { agent: future });

  assert.equal(currentRegistrations.length, 1);
  assert.equal(futureRegistrations.length, 1);
  assert.equal(futureRegistrations[0].disposed, 0);

  harness.emit("agent/disposed", { agent: future });
  assert.equal(futureRegistrations[0].disposed, 1);
  assert.equal(currentRegistrations[0].disposed, 0);

  harness.dispose();
  assert.equal(currentRegistrations[0].disposed, 1);
});

test("ZCode manifest uses one skills root and stays in version sync", () => {
  const manifest = JSON.parse(
    readFileSync(new URL("../.zcode-plugin/plugin.json", import.meta.url), "utf8"),
  );
  const packageJson = JSON.parse(
    readFileSync(new URL("../package.json", import.meta.url), "utf8"),
  );

  assert.equal(manifest.skills, "skills");
  assert.equal(manifest.version, packageJson.version);
});

test("the package ships the scripts without their bytecode caches", () => {
  const { files } = JSON.parse(
    readFileSync(new URL("../package.json", import.meta.url), "utf8"),
  );
  const scripts = "skills/delivery-video/scripts/";
  const sources = readdirSync(new URL(`../${scripts}`, import.meta.url), { withFileTypes: true })
    .filter((entry) => entry.isFile())
    .map((entry) => scripts + entry.name);

  assert.ok(sources.length > 0);
  assert.equal(shipped(files, `${scripts}__pycache__/render.cpython-314.pyc`), false);
  for (const path of sources) {
    assert.equal(shipped(files, path), true, path);
  }
});

test("user-invocable frontmatter flag keeps literal boolean semantics", () => {
  const omitted = parseSkill("---\nname: demo\ndescription: desc\n---\nbody\n");
  const enabled = parseSkill("---\nname: demo\ndescription: desc\nuser-invocable: true\n---\nbody\n");
  const disabled = parseSkill("---\nname: demo\ndescription: desc\nuser-invocable: false\n---\nbody\n");
  const noModel = parseSkill("---\nname: demo\ndescription: desc\ndisable-model-invocation: true\n---\nbody\n");

  assert.equal(omitted.invocation.userInvocable, true);
  assert.equal(enabled.invocation.userInvocable, true);
  assert.equal(disabled.invocation.userInvocable, false);
  assert.equal(noModel.invocation.modelInvocable, false);
});
