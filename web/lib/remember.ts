/**
 * What a page keeps across a reload, or a trip to another page and back, in this tab only: the window, the filters, the form.
 * Storage that is refused (a locked down browser) only means nothing is kept, never an error.
 */
export function recall<T>(name: string, accept: (value: unknown) => value is T): T | undefined {
  try {
    const raw = window.sessionStorage.getItem(name);
    if (raw === null) return undefined;
    const value: unknown = JSON.parse(raw);
    return accept(value) ? value : undefined;
  } catch {
    return undefined;
  }
}

export function keep(name: string, value: unknown): void {
  try {
    window.sessionStorage.setItem(name, JSON.stringify(value));
  } catch {
    /* nothing is kept */
  }
}
