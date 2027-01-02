/**
 * The dashboard against the real API and database: what a viewer and an admin see, and that the figures on screen are the ones the API returned for the signed in key.
 */
export {}; // a module, so these names stay in this file

type Point = { observed_on: string; metric_key: string; value_numeric: number; currency: string | null };

const money = (minor: number) => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" }).format(minor / 100);
const count = (n: number) => new Intl.NumberFormat("en-US").format(n);
const sum = (points: Point[], key: string) => points.filter((p) => p.metric_key === key).reduce((a, p) => a + p.value_numeric, 0);

const card = (label: string) => cy.contains(".card-label", label).parent().find(".card-value");

function signIn(name: "ADMIN_KEY" | "VIEWER_KEY") {
  cy.env([name]).then((env) => {
    expect(env[name], `CYPRESS_${name} is set`).to.be.a("string").and.not.be.empty;
    cy.get('[aria-label="API key"]').type(env[name], { log: false });
  });
  cy.contains("button", "Use key").click();
}

describe("the dashboard against the real API", () => {
  beforeEach(() => {
    cy.intercept("GET", "**/api/kpis*").as("kpis");
    cy.intercept("POST", "**/api/sync").as("sync");
    cy.visit("/");
    cy.contains("show here once you add your key above");
  });

  it("asks for a key, with no error, no figures and no empty-data advice, when nobody is signed in", () => {
    cy.get(".steps li").should("have.length", 3);
    cy.get('[role="alert"]').should("not.exist");
    cy.get(".card-value").should("have.length", 6).each((el) => expect(el.text()).to.eq("not available"));
    cy.contains("No stored data for this window").should("not.exist");
    cy.contains("button", "Sync now").should("be.disabled");
  });

  it("refuses a key that does not exist", () => {
    cy.get('[aria-label="API key"]').type("aah_not_a_real_key");
    cy.contains("button", "Use key").click();
    cy.get('[role="alert"]').should("have.text", "That API key was not accepted (invalid credentials). Sign out, then enter it again. If it is still refused, it may have expired or been turned off: ask your admin for a new one.");
    card("Orders").should("have.text", "not available");
  });

  it("shows 90 days of stored figures that add up to what the API returned", () => {
    signIn("VIEWER_KEY");
    cy.wait("@kpis");
    // the buttons ignore a press until the connections and the sync log are in as well
    cy.contains("button", "90 days").should("not.have.attr", "aria-disabled");
    cy.contains("button", "90 days").click();
    cy.wait("@kpis").then(({ request, response }) => {
      expect(request.url).to.contain("days=90");
      const points: Point[] = response!.body.points;
      const days = new Set(points.map((p) => p.observed_on)).size;
      expect(days, "about ninety days came back").to.be.within(90, 91);
      cy.contains("h2", "By day").parent().find("tbody tr").should("have.length", days);
      card("Orders").should("have.text", count(sum(points, "orders")));
      card("Gross sales").should("have.text", money(sum(points, "gross_sales")));
      card("Refunds").should("have.text", money(sum(points, "refunds")));
      card("Net sales").should("have.text", money(sum(points, "net_sales")));
      // The seeded figures hold no buyer counts, so that card says so. No daily order value is stored either, and the card works it out from the two figures beside it.
      card("Buyers per day").should("have.text", "not available");
      // half up, as the reports and the monthly deck round it
      card("Avg order value").should("have.text", money(Math.round(sum(points, "gross_sales") / sum(points, "orders"))));
    });
    cy.contains("button", "90 days").should("have.attr", "aria-pressed", "true");
    cy.get('[role="alert"]').should("not.exist");
  });

  it("shows a viewer the role and offers no sync it would be refused", () => {
    signIn("VIEWER_KEY");
    cy.contains("label", "Connection").find("option").should("have.length", 2);
    cy.contains("Your role: viewer.");
    cy.contains("A viewer key cannot start a sync; an admin or operator key can.");
    cy.contains("button", "Sync").should("not.exist");
  });

  it("starts a sync for an admin and follows it to its end", () => {
    signIn("ADMIN_KEY");
    cy.contains("label", "Connection").find("option").should("have.length", 2);
    cy.contains("button", "Sync now").click();
    cy.wait("@sync").its("response.statusCode").should("eq", 202);
    cy.get('[role="status"]', { timeout: 60_000 }).invoke("text").should("match", /^(Updated just now\.|The sync of .+ failed\.)/);
  });

  it("takes every figure off the screen on sign out", () => {
    signIn("VIEWER_KEY");
    card("Orders").should("not.have.text", "not available");
    cy.contains("h2", "By day").parent().find("tbody tr").should("have.length.greaterThan", 0);
    cy.contains("button", "Sign out").click();
    cy.contains("show here once you add your key above");
    cy.get('[role="alert"]').should("not.exist");
    cy.get(".card-value").each((el) => expect(el.text()).to.eq("not available"));
    cy.contains("h2", "By day").parent().find("tbody tr").should("not.exist");
    cy.contains("h2", "Recent syncs").parent().contains("No syncs recorded yet.");
    // signed out there is no connection list at all, so no account name stays behind
    cy.contains("label", "Connection").should("not.exist");
  });
});
