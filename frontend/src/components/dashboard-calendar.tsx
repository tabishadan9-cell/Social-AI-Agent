import { useState } from "react";
import { ChevronLeft, ChevronRight } from "lucide-react";
import type { Post } from "@/store/dashboard-data";

export function DashboardCalendar({ posts, onSelect, selected }: {
  posts: Post[];
  onSelect: (day: string | null) => void;
  selected: string | null;
}) {
  const [month, setMonth] = useState(() => new Date());
  const year = month.getFullYear();
  const monthIndex = month.getMonth();
  const offset = new Date(year, monthIndex, 1).getDay();
  const count = new Date(year, monthIndex + 1, 0).getDate();
  const occupied = new Set(posts.map(post => post.date.slice(0, 10)));
  const monthLabel = month.toLocaleDateString("en-US", { month: "long", year: "numeric" });

  function goTo(delta: number) {
    setMonth(new Date(year, monthIndex + delta, 1));
    onSelect(null);
  }

  return <div className="dashboard-calendar">
    <header className="calendar-controls">
      <button onClick={() => goTo(-1)} aria-label="Previous month"><ChevronLeft size={17} /></button>
      <strong>{monthLabel}</strong>
      <button onClick={() => goTo(1)} aria-label="Next month"><ChevronRight size={17} /></button>
    </header>
    <div className="calendar-grid">
      {["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(day => <span key={day}>{day}</span>)}
      {Array.from({ length: offset }, (_, index) => <span key={`blank-${index}`} />)}
      {Array.from({ length: count }, (_, index) => {
        const day = index + 1;
        const date = `${year}-${String(monthIndex + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
        return <button key={date} aria-label={`${monthLabel}, day ${day}${occupied.has(date) ? ", scheduled posts" : ""}`} aria-pressed={selected === date} onClick={() => onSelect(selected === date ? null : date)}>
          {day}{occupied.has(date) && <i aria-hidden="true" />}
        </button>;
      })}
    </div>
  </div>;
}
