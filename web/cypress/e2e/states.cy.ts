/**
 * The loading, empty, error and permission states of the dashboard, forced with cy.intercept. The first test holds the stubbed shapes to the API's own OpenAPI document, so a stub cannot drift
 * from the contract without a failure.
 */
export {}; // a module, so these names stay in this file

const API = "http://127.0.0.1:8000";

const day = (n: number) => `2026-03-${String(n).padStart(2, "0")}`;
const point = (observed_on: string, metric_key: string, value_numeric: number, currency: string | null = null) => ({ observed_on, metric_key, value_numeric, currency });
const kpis = {
  window_days: 7,
  metrics: ["gross_sales", "orders"],
  points: [point(day(2), "orders", 3), point(day(2), "gross_sales", 9000, "USD"), point(day(1), "orders", 2), point(day(1), "gross_sales", 4000, "USD")],
  last_synced_at: null as string | null,
  today: day(3),
  earlier_points: [] as ReturnType<typeof point>[],
  history_from: null as string | null,
  store_from: null as string | null,
  store_from_names: [] as string[],
  read_to: null as string | null,
  read_to_names: [] as string[],
  late: [] as { metric_key: string; label: string; first: string; accounts: string[] }[],
  disconnected: [] as { label: string; last: string }[],
  unread_stores: [] as string[],
  catalog: {},
};
const connections = { connections: [{ id: "11111111-1111-1111-1111-111111111111", platform: "shopify", external_account: "one.invalid", display_name: "Store one", status: "active", token_expires_at: null }] };

const card = (label: string) => cy.contains(".card-label", label).parent().find(".card-value");
const withKey = (w: Window) => w.localStorage.setItem("apiKey", "aah_stubbed");
const signedIn = () => cy.visit("/", { onBeforeLoad: withKey });

function stub(body: object = kpis) {
  cy.intercept("GET", "**/api/kpis*", { body }).as("kpis");
  cy.intercept("GET", "**/api/connections", { body: connections });
  cy.intercept("GET", "**/api/runs", { body: { runs: [] } });
  cy.intercept("GET", "**/api/me", { body: { role: "admin" } });
}

/** Sets `window.lateAnswerRead` once the page has read a successful kpis body and had a turn to use it, so a test can look at the screen after that and not before. */
function markWhenAnswerIsRead(w: Window & { lateAnswerRead?: boolean }) {
  const real = w.fetch.bind(w);
  w.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const res = await real(input, init);
    if (String(input).includes("/api/kpis") && res.ok) {
      const json = res.json.bind(res);
      res.json = async () => {
        const body = await json();
        w.setTimeout(() => (w.lateAnswerRead = true), 0);
        return body;
      };
    }
    return res;
  };
}

describe("the dashboard's states", () => {
  it("stubs the shapes the API's OpenAPI document declares", () => {
    cy.request(`${API}/openapi.json`).then(({ body }) => {
      const schemas = body.components.schemas;
      expect(Object.keys(kpis).sort()).to.deep.eq(Object.keys(schemas.KpiResponse.properties).sort());
      expect(Object.keys(kpis.points[0]).sort()).to.deep.eq(Object.keys(schemas.KpiPoint.properties).sort());
      expect(Object.keys(body.paths)).to.include.members(["/api/kpis", "/api/connections", "/api/runs", "/api/sync", "/api/me"]);
    });
  });

  it("while loading, says loading, never zero, and holds the window buttons", () => {
    stub();
    cy.intercept("GET", "**/api/kpis*", { body: kpis, delay: 1500 }).as("held");
    signedIn();
    card("Orders").should("have.text", "loading");
    cy.contains("Loading the stored figures.");
    cy.contains("button", "30 days").should("have.attr", "aria-disabled", "true");
    cy.contains("No stored data for this window").should("not.exist");
    cy.wait("@held");
    card("Orders").should("have.text", "5");
    cy.contains("button", "30 days").should("not.have.attr", "aria-disabled");
  });

  it("with no rows, says so and what to do, and shows no invented zeros", () => {
    stub({ ...kpis, metrics: [], points: [] });
    signedIn();
    cy.contains("No stored data for this window. Run a sync, or widen the range.");
    cy.get(".card-value").each((el) => expect(el.text()).to.eq("not available"));
  });

  it("shows a metric the connection cannot read as not available beside the ones it can", () => {
    stub();
    signedIn();
    card("Gross sales").should("have.text", "$130.00");
    card("Refunds").should("have.text", "not available");
  });

  it("works the window's order value out from gross and orders, not by adding up the daily ones", () => {
    stub({ ...kpis, points: [...kpis.points, point(day(2), "avg_order_value", 3000, "USD"), point(day(1), "avg_order_value", 2000, "USD")] });
    signedIn();
    card("Avg order value").should("have.text", "$26.00");
  });

  it("asks the API for one connection once it is picked", () => {
    stub();
    signedIn();
    cy.wait("@kpis");
    cy.contains("label", "Connection").find("select").select(connections.connections[0].id);
    cy.wait("@kpis").its("request.url").should("contain", `connection_id=${connections.connections[0].id}`);
  });

  it("on a server error, shows the reason and takes the old window's figures down", () => {
    stub();
    signedIn();
    card("Orders").should("have.text", "5");
    cy.intercept("GET", "**/api/kpis*", { statusCode: 503, body: { detail: "database unreachable: ConnectionError" } });
    cy.contains("button", "90 days").click();
    // the server's own detail names an exception, which is no use to the person reading
    cy.get('[role="alert"]').should("have.text", "The server could not answer (error 503). Try again in a moment.");
    card("Orders").should("have.text", "not available");
    cy.contains("h2", "By day").parent().find("tbody tr").should("not.exist");
    cy.contains("No stored data for this window").should("not.exist");
  });

  it("when nothing answers, says the API could not be reached", () => {
    stub();
    cy.intercept("GET", "**/api/kpis*", { forceNetworkError: true });
    signedIn();
    cy.get('[role="alert"]').should("have.text", "Could not reach the server. Check your connection, then try again.");
    cy.contains("button", "Try again");
  });

  it("does not let an answer that arrives after sign out put the figures back", () => {
    stub();
    cy.intercept("GET", "**/api/kpis*", (req) => {
      if (req.headers.authorization) req.reply({ body: kpis, delay: 1500 });
      else req.reply({ statusCode: 401, body: { detail: "missing bearer token" } });
    });
    cy.visit("/", {
      onBeforeLoad: (w) => {
        withKey(w);
        markWhenAnswerIsRead(w);
      },
    });
    cy.contains("button", "Sign out").click();
    cy.contains("show here once you add your key above");
    cy.window().its("lateAnswerRead").should("eq", true);
    card("Orders").should("have.text", "not available");
    cy.contains("h2", "By day").parent().find("tbody tr").should("not.exist");
    cy.get('[role="alert"]').should("not.exist");
  });
});
