import type { ComposerMedia, Platform, Post } from "./dashboard-data";

export type StudioAsset = ComposerMedia & { platform: Platform; size?: number; artwork?: number; duration?: string };
const assetNames = ["Agentic AI Explained", "Python Tips", "AI Voice Agent", "My AI Journey", "RAG in Action", "LangGraph Workflow", "AI for Professionals", "Build Like a Pro"];
const targets: Platform[] = ["LinkedIn", "X (Twitter)", "Instagram", "Facebook"];
export const sampleAssets: StudioAsset[] = assetNames.map((name, artwork) => ({
  id: `studio-example-${artwork}`, name, artwork, platform: targets[artwork % targets.length],
  kind: artwork === 0 || artwork === 2 ? "video" : "image",
  duration: artwork === 0 ? "0:58" : artwork === 2 ? "0:36" : undefined,
}));

export const studioIdeas = [
  "Why Agentic AI Is the Next Big Thing", "5 Python Tips Every AI Engineer Should Know",
  "How RAG Improves Real-World AI Applications", "My 10-Month Journey as an AI Engineer",
  "What Makes an AI Workflow Reliable?", "A Practical Guide to Evaluating AI Agents",
  "From Python Script to Production", "Building a Content Workflow with AI",
];

export const sampleReviews: Post[] = [
  { id:"studio-draft-ai", title:"Agentic AI vs Traditional AI", body:"Traditional AI answers questions. Agentic AI can also plan and carry out multi-step tasks.", platform:"LinkedIn", date:"", status:"Draft" },
  { id:"studio-approval-voice", title:"AI Voice Receptionist — Use Case", body:"A voice agent can answer routine customer questions and hand off complex requests.", platform:"LinkedIn", date:"", status:"Draft", approval:"Pending" },
  { id:"studio-approved-langgraph", title:"LangGraph: Build Your First Agent", body:"Start with two nodes and connect them into a workflow you can test and observe.", platform:"LinkedIn", date:"", status:"Draft", approval:"Approved" },
];
