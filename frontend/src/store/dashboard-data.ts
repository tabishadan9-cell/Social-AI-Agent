export const platforms = ["LinkedIn", "X (Twitter)", "Instagram", "Facebook"] as const;
export type Platform = typeof platforms[number];
export type ComposerMedia = { id: string; name: string; kind: "image" | "video"; artwork?: number };
type ComposerSnapshot = {
  html: string;
  media: ComposerMedia[];
  activeMedia: string;
  poll?: { question: string; options: string[] };
  cta?: { label: string; url: string };
  date: string;
  time: string;
};

export type Post = {
  id: string;
  title: string;
  body: string;
  platform: Platform;
  date: string;
  status: "Scheduled" | "Draft" | "Published";
  timezone?: string;
  workflowId?: string;
  reviewScore?: number;
  reviewPassed?: boolean;
  approval?: "Pending" | "Approved";
  selectedPlatforms?: Platform[];
  composer?: ComposerSnapshot;
};

export const initialPosts: Post[] = [
  { id: "agentic", title: "Agentic AI for Developers", platform: "LinkedIn", date: "2026-12-14T17:00", status: "Scheduled", body: "Three practical ways developers can use agentic AI." },
  { id: "python", title: "Python Tips for AI Projects", platform: "X (Twitter)", date: "2026-12-15T19:00", status: "Scheduled", body: "Three Python habits for more reliable AI projects." },
  { id: "voice", title: "Building AI Voice Agents", platform: "Instagram", date: "2026-12-16T21:00", status: "Scheduled", body: "A behind-the-scenes look at a voice agent workflow." },
];

export function readLocal<T>(key: string, defaultValue: T): T {
  try {
    const value = localStorage.getItem(key);
    return value ? JSON.parse(value) as T : defaultValue;
  } catch {
    return defaultValue;
  }
}
