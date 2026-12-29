import type { Platform, Post } from "./dashboard-data";

const january = [
  [5, "AI Agents", "LinkedIn"], [6, "Python Tips", "X (Twitter)"], [8, "Behind Scenes", "Instagram"],
  [11, "Project Update", "Facebook"], [13, "RAG Guide", "LinkedIn"],
  [15, "AI Tools That Save 10+ Hours", "LinkedIn"], [19, "My AI Project – Behind the Scenes", "Instagram"],
  [21, "Case Study", "LinkedIn"], [22, "How I Use AI in My Daily Work", "Facebook"],
  [26, "Weekly Wrap", "X (Twitter)"], [28, "Next Project", "LinkedIn"],
] as const satisfies readonly (readonly [number,string,Platform])[];

export const calendarSamples: Post[] = january.map(([day, title, platform]) => ({
  id: `calendar-sample-${day}`, title, body: `Notes and practical takeaways for ${title}.`, platform,
  date: `2027-01-${String(day).padStart(2,"0")}T${day === 19 ? "19:00" : "17:00"}`,
  status: "Scheduled", timezone: "Asia/Karachi",
}));

export const poolSamples: Post[] = [
  { id:"calendar-pool-agents", title:"Agentic AI Explained", platform:"LinkedIn" },
  { id:"calendar-pool-python", title:"Python Async in Practice", platform:"X (Twitter)" },
  { id:"calendar-pool-voice", title:"Building an AI Voice Agent", platform:"Instagram" },
  { id:"calendar-pool-stack", title:"My AI Tech Stack", platform:"LinkedIn" },
].map((item) => ({ ...item, platform:item.platform as Platform, date:"", status:"Draft", body:`A short walkthrough of ${item.title}.` }));

export const initialCalendarDay = "2027-01-15";
export function dateKey(date:Date) {
  return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,"0")}-${String(date.getDate()).padStart(2,"0")}`;
}
export function dayFromKey(key:string) {
  const [year,month,day] = key.split("-").map(Number);
  return new Date(year,month-1,day);
}
export function addDays(date:Date, days:number) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()+days);
}
export function monthName(date:Date) {
  return date.toLocaleDateString("en-US",{month:"long",year:"numeric"});
}
export function displayDate(date:string) {
  if (!date) return "Unscheduled";
  const iso = date.includes("Z") ? new Date(date) : new Date(date.slice(0,16));
  return iso.toLocaleString("en-US",{month:"short",day:"numeric",hour:"numeric",minute:"2-digit"});
}
export function currentInZone(zone="Asia/Karachi") {
  const fields = new Intl.DateTimeFormat("sv-SE",{timeZone:zone,dateStyle:"short",timeStyle:"short",hourCycle:"h23"}).format(new Date());
  return fields.replace(" ","T");
}
