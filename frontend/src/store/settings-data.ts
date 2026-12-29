export const settingsKey = "socialagent.dashboard.settings";
export const writingTones = ["Professional", "Conversational", "Technical", "Educational"] as const;
export const writingModels = ["Qwen3 1.7B", "Concise preview"] as const;
export const ruleActions = {
  autonomous: "Enable autonomous workflows",
  approvals: "Require human approval for agent drafts",
  reminders: "Show scheduling reminders",
  reviews: "Show approval requests",
  accounts: "Show account activity",
} as const;
export type RuleAction = keyof typeof ruleActions;
export type AutomationRule = { id:string; label:string; action:RuleAction; enabled:boolean };
export type NoticeKind = "scheduled" | "approvals" | "accounts";
export type Preferences = {
  profile: { name:string; email:string; avatar:string };
  writing: { guidance:string; tone:typeof writingTones[number]; tags:string[] };
  model: { name:typeof writingModels[number]; temperature:number };
  notices: Record<NoticeKind,boolean> & { badge:boolean };
  paused: boolean;
  rules: AutomationRule[];
};
export const defaultPreferences: Preferences = {
  profile:{ name:"", email:"", avatar:"" },
  writing:{ guidance:"", tone:"Professional", tags:["Clear","Practical","Concise"] },
  model:{ name:"Qwen3 1.7B", temperature:.6 },
  notices:{ badge:true, scheduled:true, approvals:true, accounts:true },
  paused:false,
  rules:[
    { id:"approval", label:"Require human approval", action:"approvals",enabled:true },
    { id:"auto", label:"Run enabled workflow steps", action:"autonomous",enabled:false },
    { id:"schedule", label:"Upcoming post reminders", action:"reminders",enabled:true },
  ],
};
