import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CrmPanel } from "@/components/CrmPanel";
import type { CrmNote } from "@/lib/types";

type Reply = { status?: number; body?: unknown };
let routes: Record<string, Reply | ((init?: RequestInit) => Reply)>;
let calls: { url: string; init?: RequestInit }[];

beforeEach(() => {
  calls = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const key = Object.keys(routes).find((pattern) => `${init?.method ?? "GET"} ${url}`.startsWith(pattern));
      if (!key) return new Response(JSON.stringify({ detail: "Not found." }), { status: 404 });
      const route = routes[key];
      const { status = 200, body = null } = typeof route === "function" ? route(init) : route;
      return new Response(JSON.stringify(body), { status });
    }),
  );
});
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const note = (label: string): CrmNote => ({
  id: `n-${label}`,
  provider: "hubspot",
  object_type: "deals",
  object_id: "123",
  label,
  note_id: "901",
  created_at: "2026-12-04T09:30:00Z",
});

describe("HubSpot panel", () => {
  it("is hidden when HubSpot is not set up", async () => {
    routes = { "GET /api/crm": { body: { provider: "hubspot", configured: false } }, "GET /api/meetings/m1/crm": { body: [] } };
    const { container } = render(<CrmPanel meetingId="m1" />);
    await vi.waitFor(() => expect(calls.some((c) => c.url === "/api/crm")).toBe(true));
    expect(container.textContent).toBe("");
  });

  it("searches, sends to the picked record and lists it", async () => {
    let sent: CrmNote[] = [];
    routes = {
      "GET /api/crm/records": { body: [{ id: "123", label: "Acme renewal", detail: "contractsent" }] },
      "GET /api/crm": { body: { provider: "hubspot", configured: true } },
      "GET /api/meetings/m1/crm": () => ({ body: sent }),
      "POST /api/meetings/m1/crm": () => {
        sent = [note("Acme renewal")];
        return { status: 201, body: sent[0] };
      },
    };
    const user = userEvent.setup();
    render(<CrmPanel meetingId="m1" />);
    await user.type(await screen.findByLabelText("Search HubSpot"), "acme");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(calls.some((c) => c.url === "/api/crm/records?type=deals&q=acme")).toBe(true);

    await user.click(await screen.findByRole("button", { name: "Send to Acme renewal" }));
    const post = calls.find((c) => c.init?.method === "POST");
    expect(JSON.parse(String(post?.init?.body))).toEqual({ object_type: "deals", object_id: "123", label: "Acme renewal" });
    expect(await screen.findByText("Sent to Acme renewal.")).toBeTruthy();
    expect(await screen.findByText("Already sent")).toBeTruthy();
  });

  it("shows HubSpot's refusal", async () => {
    routes = {
      "GET /api/crm/records": { status: 502, body: { detail: "HubSpot refused the token. Check VINXA_HUBSPOT_TOKEN and its scopes." } },
      "GET /api/crm": { body: { provider: "hubspot", configured: true } },
      "GET /api/meetings/m1/crm": { body: [] },
    };
    const user = userEvent.setup();
    render(<CrmPanel meetingId="m1" />);
    await user.type(await screen.findByLabelText("Search HubSpot"), "x");
    await user.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByText(/HubSpot refused the token/)).toBeTruthy();
  });
});
