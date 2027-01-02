"use client";

import { useCallback, type FormEvent, useRef, useState } from "react";
import { Said, useChange, useLoaded } from "@/components/operations/shared";
import { announce } from "@/lib/announce";
import { clearMarks } from "@/lib/boxes";
import { amountText, api, ApiError, formatMoney, minorUnits, type StockProduct, type SupplierBody } from "@/lib/api";
import { focusOn } from "@/lib/focus";
import { plural } from "@/lib/messages";
import { draft, redraft, useKept } from "@/lib/drafts";

const productName = (p: StockProduct) => `${p.product_title}${p.variant_title && p.variant_title !== "Default Title" ? `, ${p.variant_title}` : ""}${p.sku ? ` (${p.sku})` : ""}`;

/** What one box holds as a whole number, or nothing when it is left empty. */
function whole(filled: FormData, name: string, label: string, least: number, most?: number): number | undefined {
  const text = String(filled.get(name) ?? "").trim();
  if (!text) return undefined;
  if (!/^\d{1,7}$/.test(text) || Number(text) < least) throw new ApiError(422, `${label}: write a whole number of ${least} or more.`, [name]);
  if (most !== undefined && Number(text) > most) throw new ApiError(422, `${label}: ${most} is the most.`, [name]);
  return Number(text);
}

type Figure = "moq" | "pack_size" | "unit_cost";
/** What "Change" put into the form. */
type Drawn = { name: string; lead: number; products: string[]; figures: Figure[]; boxes: Record<Figure | "currency", string> };

const FIGURE_WORDS: Record<Figure, string> = { moq: "minimum order", pack_size: "pack size", unit_cost: "unit cost" };

/**
 * The boxes "Change" filled and nobody retyped, when a product was added here. Such a box is not sent: the supplier's products keep what they hold,
 * and the added one is not given their figure.
 */
function leftToEach(filled: FormData, was: Drawn | null): Figure[] {
  if (!was || String(filled.get("name") ?? "").trim().toLowerCase() !== was.name.toLowerCase()) return [];
  if (filled.getAll("product").every((id) => was.products.includes(String(id)))) return [];
  const text = (key: string) => String(filled.get(key) ?? "").trim();
  return (["moq", "pack_size", "unit_cost"] as const).filter(
    (key) => was.boxes[key] !== "" && text(key) === was.boxes[key] && (key !== "unit_cost" || text("currency").toUpperCase() === was.boxes.currency),
  );
}

/** What was taken away from the record the form was filled with: nothing when it was not filled by "Change", or now names another supplier. */
function takenAway(filled: FormData, was: Drawn | null): Pick<SupplierBody, "remove_products" | "clear"> {
  if (!was || String(filled.get("name") ?? "").trim().toLowerCase() !== was.name.toLowerCase()) return {};
  const ticked = new Set(filled.getAll("product").map(String));
  const removed = was.products.filter((id) => !ticked.has(id));
  const cleared = was.figures.filter((key) => !String(filled.get(key) ?? "").trim());
  return { ...(removed.length ? { remove_products: removed } : {}), ...(cleared.length ? { clear: cleared } : {}) };
}

function supplierOf(filled: FormData, was: Drawn | null = null): SupplierBody {
  const name = String(filled.get("name") ?? "").trim();
  if (!name) throw new ApiError(422, "Give the supplier a name.", ["name"]);
  const lead = whole(filled, "lead_time_days", "Lead time in days", 0, 365);
  if (lead === undefined) throw new ApiError(422, "Give the lead time in days.", ["lead_time_days"]);
  const cost = String(filled.get("unit_cost") ?? "").trim();
  const currency = String(filled.get("currency") ?? "").trim().toUpperCase();
  if (cost && !/^\d{1,9}(\.\d{1,2})?$/.test(cost)) throw new ApiError(422, "Unit cost: write an amount like 12.50.", ["unit_cost"]);
  if (cost && !/^[A-Z]{3}$/.test(currency)) throw new ApiError(422, "Currency: write the three letter code, like USD.", ["currency"]);
  // yen, won and the like have no cents, so their amount is stored as typed
  const minor = cost ? minorUnits(cost, currency) : null;
  if (cost && minor === null) throw new ApiError(422, `Unit cost: ${currency} has no cents, so write a whole amount.`, ["unit_cost"]);
  const taken = takenAway(filled, was);
  const body = {
    ...taken,
    ...(was && name.toLowerCase() === was.name.toLowerCase() ? { seen_lead_time_days: was.lead, seen_products: was.products } : {}),
    name,
    lead_time_days: lead,
    products: filled.getAll("product").map(String),
    moq: whole(filled, "moq", "Minimum order", 1),
    pack_size: whole(filled, "pack_size", "Units in a pack", 1),
    ...(minor === null ? {} : { unit_cost_minor: minor, currency }),
  };
  // figures with no product to hold them would be dropped, so nothing is saved until the products are named
  if (body.products.length === 0 && taken.remove_products)
    return { name, lead_time_days: lead, products: [], remove_products: taken.remove_products };
  if (body.products.length === 0 && (body.moq !== undefined || body.pack_size !== undefined || minor !== null))
    throw new ApiError(422, "Tick the products the minimum order, pack size and cost are for, or clear those boxes.", ["product"]);
  return body;
}

/** What one product is ordered at, so that a wrong minimum or price can be seen before an order is made. */
function terms(p: StockProduct): string {
  return [
    p.moq && p.moq > 1 ? `at least ${p.moq}` : "",
    p.pack_size && p.pack_size > 1 ? `packs of ${p.pack_size}` : "",
    p.unit_cost_minor === null || p.unit_cost_minor === undefined ? "no cost entered" : `${formatMoney(p.unit_cost_minor, p.currency ?? null)} each`,
  ]
    .filter(Boolean)
    .join(", ");
}

/** A list longer than this can be narrowed and skipped, so that nobody presses Tab through every product to pass it. */
const LONG_LIST = 8;

/**
 * The store's stock read into the hub, and the suppliers the plan orders from. `changed` reads the plan again. Where this
 * block leaves the page once there is a plan, `read` is given what a stock read came to, so the page itself can say it.
 */
export function StockSetup({ changed, read: said }: { changed: () => unknown; read?: (words: string) => void }) {
  const { data, error, reload } = useLoaded(api.stockSetup);
  const change = useChange(reload);
  const form = useRef<HTMLFormElement>(null);
  const keptSupplier = useCallback((element: HTMLFormElement | null) => {
    form.current = element;
    return draft("supplier")(element);
  }, []);
  // the supplier the form was filled from by "Change", and what it showed, so that what a person takes away is saved as taken away
  // what "Change" put in the form, kept with the words in it: a return still saves a change, not a new supplier
  const [drawn, setDrawn] = useKept("supplier-drawn", null as Drawn | null);
  const [sought, setSought] = useState("");
  const matches = (p: StockProduct, words: string) => productName(p).toLowerCase().includes(words.trim().toLowerCase());

  function find(words: string) {
    setSought(words);
    if (data) announce(`${data.products.filter((p) => matches(p, words)).length} of ${data.products.length} products`);
  }

  const readStock = () =>
    void change.run("Reading the stock from the store", async () => {
      const read = await api.readStock();
      const words = [`Read ${plural(read.variants, "product")} from ${read.store}. The plan is made.`, ...(read.not_read ?? [])].join(" ");
      said?.(words);
      await changed();
      return said ? "" : words;
    });

  function takeOff() {
    if (!form.current) return;
    const ticked = new FormData(form.current).getAll("product").map(String);
    void change.run("Taking the products off their supplier", async () => {
      if (ticked.length === 0) throw new ApiError(422, "Tick the products to take off their supplier first.", ["product"]);
      const { products } = await api.clearSupplier(ticked);
      // the button goes with the last supplied product, so the keyboard is put on the one beside it first
      if (!data?.products.some((p) => p.supplier && !ticked.includes(p.id))) focusOn(form.current?.querySelector<HTMLElement>('button[type="submit"]'), true);
      // an emptied form remembers nothing of what "Change" put in it
      setDrawn(null);
      form.current?.reset();
      setSought("");
      await changed();
      return products ? `${plural(products, "product")} taken off the supplier.` : "None of the ticked products had a supplier.";
    });
  }

  /** Puts what is held about a supplier into the form. A figure its products do not share is left empty, which keeps each one's own. */
  function fill(name: string, lead: number) {
    const held = form.current;
    if (!held || !data) return;
    held.reset();
    clearMarks(held);
    change.quiet();
    setSought("");
    const own = data.products.filter((p) => p.supplier === name);
    const shared = <T,>(read: (p: StockProduct) => T) => (own.length && own.every((p) => read(p) === read(own[0])) ? read(own[0]) : null);
    const box = (key: string) => held.elements.namedItem(key) as HTMLInputElement;
    box("name").value = name;
    box("lead_time_days").value = String(lead);
    held.querySelectorAll<HTMLInputElement>('[name="product"]').forEach((tick) => (tick.checked = own.some((p) => p.id === tick.value)));
    const [moq, pack, cost, currency] = [shared((p) => p.moq), shared((p) => p.pack_size), shared((p) => p.unit_cost_minor), shared((p) => p.currency)];
    box("moq").value = moq && moq > 1 ? String(moq) : "";
    box("pack_size").value = pack && pack > 1 ? String(pack) : "";
    const costed = cost !== null && cost !== undefined && currency;
    box("unit_cost").value = costed ? amountText(cost, currency) : "";
    box("currency").value = costed ? currency : "";
    setDrawn({
      name,
      lead,
      products: own.map((p) => p.id),
      boxes: { moq: box("moq").value, pack_size: box("pack_size").value, unit_cost: box("unit_cost").value, currency: box("currency").value },
      figures: [...(moq && moq > 1 ? (["moq"] as const) : []), ...(pack && pack > 1 ? (["pack_size"] as const) : []), ...(costed ? (["unit_cost"] as const) : [])],
    });
    // filled without anything being typed, so it is written down here
    redraft(held);
    focusOn(box("lead_time_days"));
    announce(`${name} is in the form, with its products ticked.`);
  }

  function remove(name: string) {
    void change.run("Removing the supplier", async () => {
      const { products } = await api.removeSupplier(name);
      // the row and its button go, so the keyboard is put on the block's name first
      focusOn(form.current?.closest("details")?.querySelector<HTMLElement>(":scope > summary"), true);
      setDrawn(null);
      form.current?.reset();
      await changed();
      return `${name} is removed.${products ? ` ${plural(products, "product")} no longer ${products === 1 ? "has" : "have"} a supplier.` : ""}`;
    });
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    void change.run("Saving the supplier", async () => {
      const body = supplierOf(filled, drawn);
      const kept = leftToEach(filled, drawn);
      for (const key of kept) {
        if (key === "unit_cost") {
          delete body.unit_cost_minor;
          delete body.currency;
        } else delete body[key];
      }
      const saved = await api.saveSupplier(body);
      const own = kept.length
        ? ` The products you added were not given the ${kept.map((k) => FIGURE_WORDS[k]).join(" and ")} shown in the form. To set one for them, tick only them and type it here: the name and lead time are filled in again.`
        : "";
      setDrawn(null);
      form.current?.reset();
      setSought("");
      await changed();
      // filled by hand, not by "Change": saving these few then adds to the supplier and takes nothing off
      if (kept.length && form.current) {
        (form.current.elements.namedItem("name") as HTMLInputElement).value = saved.name;
        (form.current.elements.namedItem("lead_time_days") as HTMLInputElement).value = String(saved.lead_time_days);
      }
      const off = body.remove_products?.length ?? 0;
      const dropped = off ? ` ${plural(off, "product")} no longer ${off === 1 ? "has" : "have"} this supplier.` : "";
      return `${saved.name} is saved, with a lead time of ${plural(saved.lead_time_days, "day")}${saved.products ? `, for ${plural(saved.products, "product")}` : ""}.${dropped}${own}`;
    });
  }

  return (
    <div className="stock-setup" data-focus-home>
      <button type="button" className="primary" onClick={readStock} data-focus-target>
        Read stock from the store
      </button>
      {data && data.products.length > 0 ? (
        <details className="ask">
          <summary>Suppliers and lead times</summary>
          {data.suppliers.length > 0 ? (
            <ul className="signing-list" aria-label="Suppliers">
              {data.suppliers.map((s) => {
                const own = data.products.filter((p) => p.supplier === s.name);
                return (
                  <li key={s.name} data-focus-home>
                    <strong data-focus-target>{s.name}</strong>: {plural(s.lead_time_days, "day")}, {plural(own.length, "product")}
                    {own.map((p) => (
                      <div className="muted small" key={p.id}>
                        {productName(p)}: {terms(p)}
                      </div>
                    ))}
                    <button type="button" className="linkish" aria-label={`Change ${s.name}`} onClick={() => fill(s.name, s.lead_time_days)}>
                      Change
                    </button>
                    <details className="ask">
                      <summary aria-label={`Remove ${s.name}`}>Remove</summary>
                      <p>Its products stay, without a supplier. Orders already received keep the name.</p>
                      <button type="button" className="linkish" aria-label={`Yes, remove it: ${s.name}`} onClick={() => remove(s.name)}>
                        Yes, remove it
                      </button>
                    </details>
                  </li>
                );
              })}
            </ul>
          ) : null}
          <form ref={keptSupplier} className="signing-form" aria-label="Add or change a supplier" onSubmit={save} noValidate>
            <label className="field">
              Supplier name (an existing name changes that supplier)
              <input name="name" autoComplete="off" maxLength={120} />
            </label>
            <label className="field">
              Lead time in days
              <input name="lead_time_days" inputMode="numeric" autoComplete="off" />
            </label>
            <fieldset>
              <legend>Products ordered from this supplier</legend>
              {data.products.length > LONG_LIST ? (
                <div className="product-tools">
                  <label className="field">
                    Find a product in this list (optional)
                    {/* Enter in this box narrows the list; it does not save the supplier */}
                    <input type="search" autoComplete="off" value={sought} onChange={(e) => find(e.target.value)} onKeyDown={(e) => (e.key === "Enter" ? e.preventDefault() : undefined)} />
                  </label>
                  <button type="button" className="linkish" onClick={() => focusOn(form.current?.querySelector<HTMLInputElement>('[name="moq"]'))}>
                    Skip the product list
                  </button>
                </div>
              ) : null}
              <div className="product-list">
                {data.products.map((p) => (
                  <label key={p.id} className="check" hidden={!matches(p, sought)}>
                    <input type="checkbox" name="product" value={p.id} />
                    <span>
                      {productName(p)}
                      {p.supplier ? <> <span className="muted small now">now {p.supplier}</span></> : null}
                    </span>
                  </label>
                ))}
              </div>
            </fieldset>
            <label className="field">
              Minimum order for the ticked products (optional)
              <input name="moq" inputMode="numeric" autoComplete="off" />
            </label>
            <label className="field">
              Units in a pack (optional)
              <input name="pack_size" inputMode="numeric" autoComplete="off" />
            </label>
            <label className="field">
              Unit cost of the ticked products (optional)
              <input name="unit_cost" inputMode="decimal" autoComplete="off" />
            </label>
            <label className="field">
              Currency of the cost (optional)
              <input name="currency" autoComplete="off" maxLength={10} />
            </label>
            <button type="submit" className="primary">
              Save supplier
            </button>
            {data.products.some((p) => p.supplier) ? (
              <button type="button" className="linkish" onClick={takeOff}>
                Take the ticked products off their supplier
              </button>
            ) : null}
          </form>
        </details>
      ) : null}
      <Said change={change} loadError={error} />
      {/* without the suppliers there is no form, so a read that failed is offered again here and not only by reloading the page */}
      {error && !data ? (
        <button type="button" className="linkish" onClick={() => void reload(true)}>
          Try again to load the suppliers
        </button>
      ) : null}
    </div>
  );
}
