import { Pencil, Trash2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { createUser, deleteUser, getUsers, updateUser } from "../services/newsApi";

const EMPTY = { username: "", name: "", email: "", password: "", is_active: true };

export default function AdminUsers() {
  const [users, setUsers] = useState([]);
  const [form, setForm] = useState(EMPTY);
  const [editingId, setEditingId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [message, setMessage] = useState({ error: "", success: "" });

  const load = useCallback(async () => {
    try {
      const data = await getUsers();
      setUsers(Array.isArray(data?.items) ? data.items : []);
    } catch (err) {
      setMessage({ error: err.message || "Unable to load users.", success: "" });
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  function reset() { setEditingId(null); setForm(EMPTY); }
  function edit(user) {
    setEditingId(user.id);
    setForm({ username: user.username || "", name: user.name || "", email: user.email || "", password: "", is_active: user.is_active !== false });
    setMessage({ error: "", success: "" });
  }

  async function save(event) {
    event.preventDefault();
    setMessage({ error: "", success: "" });
    if (!editingId && form.password.length < 8) return setMessage({ error: "Password must contain at least 8 characters.", success: "" });
    const payload = { ...form };
    if (editingId && !payload.password) delete payload.password;
    try {
      if (editingId) await updateUser(editingId, payload); else await createUser(payload);
      setMessage({ error: "", success: editingId ? "User updated successfully." : "User added successfully." });
      reset(); await load();
    } catch (err) {
      setMessage({ error: err.message || "Unable to save user.", success: "" });
    }
  }

  async function remove(user) {
    if (!window.confirm(`Delete user ${user.username}?`)) return;
    try {
      await deleteUser(user.id); await load();
      setMessage({ error: "", success: "User deleted successfully." });
    } catch (err) {
      setMessage({ error: err.message || "Unable to delete user.", success: "" });
    }
  }

  const fields = [
    ["username", "Username", "text"], ["name", "Full name", "text"],
    ["email", "Email", "email"], ["password", editingId ? "New password (optional)" : "Password", "password"],
  ];

  return <div className="mx-auto max-w-6xl space-y-6 px-4 py-8">
    <div><h1 className="section-title">User management</h1><p className="mt-2 text-patrika-muted">Add, view, edit, deactivate, and delete app users.</p></div>
    {message.error ? <p className="rounded-lg bg-red-50 p-3 font-semibold text-red-800">{message.error}</p> : null}{message.success ? <p className="rounded-lg bg-emerald-50 p-3 font-semibold text-emerald-800">{message.success}</p> : null}
    <form onSubmit={save} className="grid gap-4 rounded-xl border bg-white p-5 dark:bg-patrika-dark-surface md:grid-cols-2">
      {fields.map(([key, label, type]) => <label key={key} className="text-sm font-bold">{label}<input required={key !== "password" || !editingId} type={type} minLength={key === "password" && !editingId ? 8 : undefined} maxLength={key === "email" ? 254 : 128} value={form[key]} onChange={(e) => setForm({ ...form, [key]: e.target.value })} className="mt-2 w-full rounded-lg border p-3 font-normal dark:bg-patrika-dark" /></label>)}
      <label className="flex items-center gap-2 text-sm font-bold"><input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />Active user</label>
      <div className="flex justify-end gap-2"><button type="button" onClick={reset} className="rounded-lg border px-4 py-2 font-bold">Clear</button><button className="rounded-lg bg-patrika-navy px-4 py-2 font-bold text-white">{editingId ? "Save changes" : "Add user"}</button></div>
    </form>
    <div className="overflow-x-auto rounded-xl border bg-white dark:bg-patrika-dark-surface"><table className="min-w-full text-left text-sm"><thead><tr className="border-b"><th className="p-4">Username</th><th className="p-4">Name</th><th className="p-4">Email</th><th className="p-4">Status</th><th className="p-4">Actions</th></tr></thead><tbody>
      {users.map((user) => <tr key={user.id} className="border-b last:border-0"><td className="p-4 font-bold">{user.username}</td><td className="p-4">{user.name}</td><td className="p-4">{user.email}</td><td className="p-4">{user.is_active ? "Active" : "Inactive"}</td><td className="p-4"><button onClick={() => edit(user)} aria-label={`Edit ${user.username}`} className="mr-3 text-blue-700"><Pencil className="h-4 w-4" /></button><button onClick={() => remove(user)} aria-label={`Delete ${user.username}`} className="text-red-700"><Trash2 className="h-4 w-4" /></button></td></tr>)}
    </tbody></table>{!loading && !users.length ? <p className="p-6 text-center text-patrika-muted">No users have been added yet.</p> : null}{loading ? <p className="p-6 text-center">Loading users…</p> : null}</div>
  </div>;
}
