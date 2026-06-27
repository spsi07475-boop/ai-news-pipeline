import { KeyRound, LogOut, Newspaper, Users } from "lucide-react";
import { useState } from "react";
import AdminDashboard from "./AdminDashboard";
import AdminSecurity from "./AdminSecurity";
import AdminUsers from "./AdminUsers";
import { clearAdminSession, hasAdminSession, loginAdmin } from "../services/newsApi";

function AdminLogin({ onSuccess }) {
  const [username, setUsername] = useState("demo");
  const [password, setPassword] = useState("demo123");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function submit(event) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      await loginAdmin(username.trim(), password);
      onSuccess();
    } catch (err) {
      setError(err.message || "Unable to sign in.");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="page-shell grid min-h-[75dvh] place-items-center">
      <form onSubmit={submit} className="w-full max-w-md space-y-5 rounded-xl border border-patrika-line bg-white p-7 shadow-lg dark:border-white/10 dark:bg-patrika-dark-surface">
        <div><p className="eyebrow">Samaya Patrika Admin</p><h1 className="section-title mt-2">Secure sign in</h1></div>
        {error ? <p className="rounded-lg bg-red-50 p-3 text-sm font-semibold text-red-800">{error}</p> : null}
        <label className="block text-sm font-bold">Admin name<input required maxLength={64} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} className="mt-2 w-full rounded-lg border p-3 font-normal dark:bg-patrika-dark" /></label>
        <label className="block text-sm font-bold">Password<input required maxLength={128} type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} className="mt-2 w-full rounded-lg border p-3 font-normal dark:bg-patrika-dark" /></label>
        <button disabled={loading} className="w-full rounded-lg bg-patrika-navy p-3 font-bold text-white disabled:opacity-60">{loading ? "Signing in…" : "Sign in"}</button>
      </form>
    </div>
  );
}

export default function AdminPortal() {
  const [authenticated, setAuthenticated] = useState(hasAdminSession());
  const [tab, setTab] = useState("news");
  if (!authenticated) return <AdminLogin onSuccess={() => setAuthenticated(true)} />;

  const tabs = [["news", "News", Newspaper], ["users", "Users", Users], ["security", "Security", KeyRound]];
  return <>
    <nav className="border-b bg-white px-4 py-3 dark:bg-patrika-dark-surface"><div className="mx-auto flex max-w-6xl flex-wrap gap-2">
      {tabs.map(([id, label, Icon]) => <button key={id} onClick={() => setTab(id)} className={`flex items-center gap-2 rounded-lg px-4 py-2 text-sm font-bold ${tab === id ? "bg-patrika-navy text-white" : "border"}`}><Icon className="h-4 w-4" />{label}</button>)}
      <button onClick={() => { clearAdminSession(); setAuthenticated(false); }} className="ml-auto flex items-center gap-2 rounded-lg border px-4 py-2 text-sm font-bold"><LogOut className="h-4 w-4" />Log out</button>
    </div></nav>
    {tab === "news" ? <AdminDashboard /> : tab === "users" ? <AdminUsers /> : <AdminSecurity />}
  </>;
}
