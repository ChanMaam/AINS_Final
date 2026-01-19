// lib/services/contacts.ts
import { http } from "@/lib/http";

export type ContactStatus = "active" | "inactive";

export type Contact = {
  id: string;
  name: string;
  email: string;          // may be ""
  phone: string;          // may be ""
  status: ContactStatus;  // ✅ NEW
};

export type ContactInput = {
  id?: string;
  name: string;
  email?: string;          // ✅ OPTIONAL now
  phone?: string;          // optional
  status?: ContactStatus;  // ✅ NEW
};

export async function listContacts(): Promise<Contact[]> {
  const data = await http.get("/contacts");

  const arr: any[] = Array.isArray(data)
    ? data
    : Array.isArray((data as any)?.items)
    ? (data as any).items
    : [];

  return arr.map((r) => ({
    id: String(r?.id ?? ""),
    name: String(r?.name ?? ""),
    email: String(r?.email ?? ""),
    phone: String(r?.phone ?? ""),
    status: (String(r?.status ?? "active").toLowerCase() === "inactive"
      ? "inactive"
      : "active") as ContactStatus,
  }));
}

export async function upsertContacts(
  rows: Contact[]
): Promise<{ updated: number; inserted: number }> {
  return http.post("/contacts/import?mode=append", { items: rows });
}

export async function replaceContacts(
  rows: Contact[]
): Promise<{ replaced: number }> {
  return http.post("/contacts/import?mode=replace", { items: rows });
}

export async function createContact(input: ContactInput): Promise<Contact> {
  const data = await http.post("/contacts", input);

  return {
    id: String((data as any)?.id ?? ""),
    name: String((data as any)?.name ?? ""),
    email: String((data as any)?.email ?? ""),
    phone: String((data as any)?.phone ?? ""),
    status: (String((data as any)?.status ?? "active").toLowerCase() === "inactive"
      ? "inactive"
      : "active") as ContactStatus,
  };
}

export async function setContactStatus(
  id: string,
  status: ContactStatus
): Promise<{ ok: boolean; id: string; status: ContactStatus }> {
  const s = status === "inactive" ? "inactive" : "active";

  const data = await http.patch(
    `/contacts/${encodeURIComponent(id)}/status`,
    { status: s }
  );

  return {
    ok: Boolean((data as any)?.ok ?? true),
    id: String((data as any)?.id ?? id),
    status: (String((data as any)?.status ?? s) === "inactive"
      ? "inactive"
      : "active") as ContactStatus,
  };
}

export async function deleteContact(
  id: string
): Promise<{ deleted: boolean }> {
  const data = await http.delete(`/contacts/${encodeURIComponent(id)}`);
  return {
    deleted: Boolean((data as any)?.deleted ?? false),
  };
}
