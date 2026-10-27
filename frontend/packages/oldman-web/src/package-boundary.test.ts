import { describe, expect, expectTypeOf, it } from "vitest";
import {
  ComponentRegistry,
  EventStreamClient,
  OLDMAN_WEB_VERSION,
  SESSION_INVALIDATED_EVENT
} from "./index";
import type { SessionInvalidatedPayload } from "./index";
import { EventStreamClient as SubpathEventStreamClient } from "./sse/index";
import {
  DashboardFeedback,
  DashboardModal,
  DashboardPage,
  createDashboardComponentLoaders,
  createDashboardCrudComponentLoaders
} from "./dashboard/index";
import { Table, TagsInput } from "./components/index";
import type { ModalDynamicContentMountDetail } from "./components/index";
import { createFrameworkComponentLoaders, oldmanComponentNames } from "./components/loaders";
import packageJson from "../package.json";

describe("oldman-web package boundary", () => {
  it("keeps the root entry light and usable", () => {
    expect(OLDMAN_WEB_VERSION).toMatch(/^\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/);
    expect(new ComponentRegistry()).toBeInstanceOf(ComponentRegistry);
  });

  it("exports the same SSE client from the root and dedicated subpath", () => {
    expect(EventStreamClient).toBe(SubpathEventStreamClient);
    expect(SESSION_INVALIDATED_EVENT).toBe("oldman.session.invalidated");
    expectTypeOf<SessionInvalidatedPayload>().toMatchTypeOf<{
      login_url: string;
      message: string;
      title: string;
    }>();
  });

  it("exposes dashboard shell types and shared theme component defaults", async () => {
    const page = new DashboardPage({ root: document.body });
    const loaders = createDashboardComponentLoaders();

    expect(page).toBeInstanceOf(DashboardPage);
    expect(loaders).toHaveProperty("table");
    expect(loaders).toHaveProperty("apex-chart");
    expect(await loaders.feedback?.()).toBe(DashboardFeedback);
    expect(await loaders.modal?.()).toBe(DashboardModal);
    expect(DashboardFeedback.name).toBe("DashboardFeedback");
    expect(DashboardModal.name).toBe("DashboardModal");
  });

  it("registers exactly the components the package publishes", () => {
    // The Admin cannot be rebuilt by projects and registers the Dashboard registry built on this one, so a published
    // component missing from either would be one an Admin template or form field can name but never mount.
    const published = Object.keys(packageJson.exports)
      .filter((name) => name.startsWith("./components/"))
      .map((name) => name.slice("./components/".length));

    expect([...oldmanComponentNames].sort()).toEqual(published.sort());
    expect(Object.keys(createFrameworkComponentLoaders()).sort()).toEqual(published.sort());
    expect(Object.keys(createDashboardComponentLoaders()).sort()).toEqual(published.sort());
  });

  it("loads every component from the module it is named after", async () => {
    // Each loader is a hand-written import: one pointing at another module would mount the wrong component under the
    // right name. The Dashboard registry replaces modal and feedback with its theme adapters.
    const dashboardAdapters = new Set(["feedback", "modal"]);
    const framework = createFrameworkComponentLoaders();
    const dashboard = createDashboardComponentLoaders();

    for (const name of oldmanComponentNames) {
      const componentModule = (await import(`./components/${name}.ts`)) as Record<string, unknown>;
      const dashboardModule = dashboardAdapters.has(name)
        ? ((await import(`./dashboard/${name}.ts`)) as Record<string, unknown>)
        : componentModule;

      expect(Object.values(componentModule), `framework loader for ${name}`).toContain(await framework[name]());
      expect(Object.values(dashboardModule), `Dashboard loader for ${name}`).toContain(await dashboard[name]?.());
    }
  });

  it("declares all framework component subpaths required by the audit", () => {
    expect(oldmanComponentNames).toContain("apex-chart");
    expect(oldmanComponentNames).toContain("alert");
    expect(oldmanComponentNames).toContain("avatar");
    expect(oldmanComponentNames).toContain("carousel");
    expect(oldmanComponentNames).toContain("color-picker");
    expect(oldmanComponentNames).toContain("countdown");
    expect(oldmanComponentNames).toContain("gallery");
    expect(oldmanComponentNames).toContain("input-spinner");
    expect(oldmanComponentNames).toContain("slug-input");
    expect(oldmanComponentNames).toContain("tags-input");
    expect(oldmanComponentNames).toContain("multi-step-form");
    expect(oldmanComponentNames).toContain("tabs");
    expect(oldmanComponentNames).toContain("tooltip");
    expect(oldmanComponentNames).toContain("popover");
    expect(oldmanComponentNames).toContain("rich-text-editor");
    expect(oldmanComponentNames).toContain("table");
    expect(oldmanComponentNames).toContain("history-back");
    expect(Table.componentName).toBe("table");
    expect(TagsInput.componentName).toBe("tags-input");
    expectTypeOf<ModalDynamicContentMountDetail>().toHaveProperty("waitUntil");
  });

  it("keeps the CRUD loader set light and accepts shared theme adapter overrides", async () => {
    const loaders = createDashboardCrudComponentLoaders({
      feedback: async () => DashboardFeedback
    });

    expect(Object.keys(loaders).sort()).toEqual(["feedback", "sidebar-menu", "table"]);
    expect(await loaders.feedback?.()).toBe(DashboardFeedback);
    expect(loaders).not.toHaveProperty("apex-chart");
    expect(loaders).not.toHaveProperty("date-time-picker");
    expect(loaders).not.toHaveProperty("select");
  });
});
