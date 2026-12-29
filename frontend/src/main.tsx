import { currentAccount } from "./services/demo-auth";
import { errorText, type User } from "./services/api";
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { AuthPage } from "./pages/auth-page";
import { DashboardPage } from "./pages/dashboard-page";
import "./index.css";

function App() {
  const [account,setAccount]=useState<User|null>(null);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState("");
  const [retry,setRetry]=useState(0);
  const [path, setPath] = useState(window.location.pathname);
  useEffect(() => {
    const updatePath = () => setPath(window.location.pathname);
    window.addEventListener("popstate", updatePath);
    return () => window.removeEventListener("popstate", updatePath);
  }, []);

  function navigate(next: string) {
    if (next === window.location.pathname) return;
    window.history.pushState({}, "", next);
    setPath(next);
    window.scrollTo(0, 0);
  }

  const inDashboard=path.startsWith("/dashboard");
  useEffect(()=>{
    if(!inDashboard){setAccount(null);return;}
    let active=true;
    setLoading(true);
    setError("");
    currentAccount().then(user=>{
      if(!active)return;
      if(user)setAccount(user);
      else navigate("/");
    }).catch(failure=>{if(active)setError(errorText(failure));}).finally(()=>{if(active)setLoading(false);});
    return()=>{active=false;};
  },[inDashboard,retry]);

  const route = path.replace(/\/$/, "");
  const creating = route === "/dashboard/create";
  const studio = route === "/dashboard/studio";
  const calendar = route === "/dashboard/calendar";
  const accounts = route === "/dashboard/accounts";
  const agents = route === "/dashboard/agents";
  const analytics = route === "/dashboard/analytics";
  const history = route === "/dashboard/history";
  const settings = route === "/dashboard/settings";
  if(inDashboard && !account) return <main className="dash-shell">
    {error ? <><p role="alert">{error}</p><button className="dash-primary" onClick={()=>setRetry(value=>value+1)}>Retry</button><button onClick={()=>navigate("/")}>Back to sign in</button></> : <p role="status">{loading?"Loading your account…":"Checking your session…"}</p>}
  </main>;
  return account && (route === "/dashboard" || creating || studio || calendar || accounts || agents || analytics || history || settings)
    ? <DashboardPage account={account} navigateToLogin={() => navigate("/")} creating={creating} studio={studio} calendar={calendar} accounts={accounts} agents={agents} analytics={analytics} history={history} setHistory={() => navigate("/dashboard/history")} settings={settings} setSettings={() => navigate("/dashboard/settings")} setAnalytics={() => navigate("/dashboard/analytics")} setAgents={() => navigate("/dashboard/agents")} setAccounts={() => navigate("/dashboard/accounts")} setCalendar={() => navigate("/dashboard/calendar")} setStudio={() => navigate("/dashboard/studio")} setCreating={value => navigate(value ? "/dashboard/create" : "/dashboard")} />
    : <AuthPage openDashboard={() => navigate("/dashboard")} />;
}

createRoot(document.getElementById("root")!).render(<App />);
