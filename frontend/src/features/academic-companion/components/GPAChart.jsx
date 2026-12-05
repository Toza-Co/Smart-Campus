import {
  ResponsiveContainer,
  BarChart,
  Bar,
  XAxis,
  YAxis,
  CartesianGrid,
  Tooltip,
} from "recharts";

export default function GPAChart({ currentGPA, projectedGPA }) {
  const data = [
    { name: "Current", gpa: currentGPA },
    { name: "Projected", gpa: projectedGPA },
  ];

  return (
    <div className="gpa-chart">
      <ResponsiveContainer width="100%" height={210}>
        <BarChart data={data}>
          <CartesianGrid strokeDasharray="3 3" vertical={false} />
          <XAxis dataKey="name" />
          <YAxis domain={[0, 4]} />
          <Tooltip />
          <Bar
            dataKey="gpa"
            fill="#087BF5"
            radius={[8, 8, 0, 0]}
            maxBarSize={70}
          />
        </BarChart>
      </ResponsiveContainer>
    </div>
  );
}