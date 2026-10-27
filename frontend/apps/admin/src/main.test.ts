import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

describe("oldman-admin frontend", () => {
  it("consumes dashboard framework through oldman-web public entries", () => {
    const source = readFileSync(resolve("src/main.ts"), "utf-8");
    const cssSource = readFileSync(resolve("src/admin.css"), "utf-8");

    expect(source).toContain('from "oldman-web/core"');
    expect(source).toContain('from "oldman-web/dashboard"');
    // Every framework component, with the Dashboard modal and feedback, comes from oldman-web's own registry, on both
    // page classes the Admin mounts: its shell pages and the auth pages (login, password reset).
    expect(source.split("componentLoaders: createDashboardComponentLoaders()")).toHaveLength(3);
    expect(source).toContain("authPage: AdminAuthPage");
    expect(source).not.toContain("createDashboardCrudComponentLoaders");
    expect(source).not.toContain('"form-modal"');
    expect(source).not.toContain('oldman-web/dashboard/form-modal');
    expect(source).not.toContain("class AdminFormModal");
    expect(source).not.toContain("handleSubmitResponse");
    expect(source).not.toContain("turboPrefetch");
    expect(source).toContain('"./admin.css"');
    expect(cssSource).toContain('"oldman-web/styles/tailwind.css"');
    expect(cssSource).toContain('"oldman-web/styles/icons.css"');
    expect(cssSource).not.toContain(".oldman-sidebar {");
    expect(source).not.toContain("@app/");
    expect(source).not.toContain("/static/oldman-admin/");
    expect(source).toContain("readAdminBasePath()");
    expect(source).toContain("sidebarOptions: { defaultDashboardPath: adminBasePath }");
    // Startup, the empty notification state and the login redirect come from oldman-web.
    expect(source).toContain("startDashboard({");
    expect(source).not.toContain("emptyNotificationTemplate");
    expect(source).not.toContain("/login");
    expect(source).not.toContain('defaultDashboardPath: "/admin"');
    expect(source).not.toContain("pageLoader: async () => undefined");
  });
});
