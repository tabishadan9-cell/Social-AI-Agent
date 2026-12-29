import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";

export default function ProviderChart({ data, label }:{
  data:{day:string;value:number;posts:number}[]; label:string;
}) {
  return <ResponsiveContainer width="100%" height={190}>
    <LineChart data={data}><CartesianGrid stroke="#343751"/><XAxis dataKey="day" stroke="#babdd6"/>
      <YAxis yAxisId="metric" stroke="#babdd6" allowDecimals={false}/>
      <YAxis yAxisId="coverage" orientation="right" stroke="#38d6ee" allowDecimals={false}/>
      <Tooltip/>
      <Line yAxisId="metric" dataKey="value" name={label} stroke="#a685ff" strokeWidth={2} isAnimationActive={false}/>
      <Line yAxisId="coverage" dataKey="posts" name="Measured deliveries" stroke="#38d6ee" isAnimationActive={false}/>
    </LineChart>
  </ResponsiveContainer>;
}
