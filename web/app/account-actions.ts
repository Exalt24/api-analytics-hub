/** For the Inventory and Reports pages, which read the database through this server: whether a key is accepted and which role it has. */
import type { Account } from "@/lib/account";
import { call } from "@/lib/call";

export const accountAction = (raw: unknown) => call<Account>("account", raw);
