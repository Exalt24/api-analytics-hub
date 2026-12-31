"use client";

import { type FormEvent, useRef } from "react";
import { Said, useChange, useLoaded } from "@/components/operations/shared";
import { api, ApiError, minorUnits, type StockProduct, type SupplierBody } from "@/lib/api";
import { plural } from "@/lib/messages";

const productName = (p: StockProduct) => `${p.product_title}${p.variant_title && p.variant_title !== "Default Title" ? `, ${p.variant_title}` : ""}${p.sku ? ` (${p.sku})` : ""}`;

/** What one box holds as a whole number, or nothing when it is left empty. */
function whole(filled: FormData, name: string, label: string, least: number, most?: number): number | undefined {
  const text = String(filled.get(name) ?? "").trim();
  if (!text) return undefined;
  if (!/^\d{1,7}$/.test(text) || Number(text) < least) throw new ApiError(422, `${label}: write a whole number of ${least} or more.`, [name]);
  if (most !== undefined && Number(text) > most) throw new ApiError(422, `${label}: ${most} is the most.`, [name]);
  return Number(text);
}

function supplierOf(filled: FormData): SupplierBody {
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
  return {
    name,
    lead_time_days: lead,
    products: filled.getAll("product").map(String),
    moq: whole(filled, "moq", "Minimum order", 1),
    pack_size: whole(filled, "pack_size", "Units in a pack", 1),
    ...(minor === null ? {} : { unit_cost_minor: minor, currency }),
  };
}

/** The store's stock read into the hub, and the suppliers the plan orders from. `changed` reads the plan again. */
export function StockSetup({ changed }: { changed: () => unknown }) {
  const { data, error, reload } = useLoaded(api.stockSetup);
  const change = useChange(reload);
  const form = useRef<HTMLFormElement>(null);

  const readStock = () =>
    void change.run("Reading the stock from the store", async () => {
      const read = await api.readStock();
      await changed();
      return [`Read ${plural(read.variants, "product")} from ${read.store}. The plan is made.`, ...(read.not_read ?? [])].join(" ");
    });

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const filled = new FormData(event.currentTarget);
    void change.run("Saving the supplier", async () => {
      const saved = await api.saveSupplier(supplierOf(filled));
      form.current?.reset();
      await changed();
      return `${saved.name} is saved, with a lead time of ${plural(saved.lead_time_days, "day")}${saved.products ? `, for ${plural(saved.products, "product")}` : ""}.`;
    });
  }

  return (
    <div>
      <button type="button" className="primary" onClick={readStock}>
        Read stock from the store
      </button>
      {data && data.products.length > 0 ? (
        <details className="ask">
          <summary>Suppliers and lead times</summary>
          {data.suppliers.length > 0 ? (
            <ul className="signing-list" aria-label="Suppliers">
              {data.suppliers.map((s) => (
                <li key={s.name}>
                  <strong>{s.name}</strong>: {plural(s.lead_time_days, "day")}, {plural(data.products.filter((p) => p.supplier === s.name).length, "product")}
                </li>
              ))}
            </ul>
          ) : null}
          <form ref={form} className="signing-form" aria-label="Add or change a supplier" onSubmit={save} noValidate>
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
              {data.products.map((p) => (
                <label key={p.id} className="check">
                  <input type="checkbox" name="product" value={p.id} /> {productName(p)}
                  {p.supplier ? <span className="muted small"> now {p.supplier}</span> : null}
                </label>
              ))}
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
              <input name="currency" autoComplete="off" maxLength={3} />
            </label>
            <button type="submit" className="primary">
              Save supplier
            </button>
          </form>
        </details>
      ) : null}
      <Said change={change} loadError={error} />
    </div>
  );
}
