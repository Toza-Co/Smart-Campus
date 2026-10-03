const API_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

export default function Home() {
  return (
    <main
      style={{
        minHeight: "100vh",
        display: "flex",
        flexDirection: "column",
        alignItems: "center",
        justifyContent: "center",
        gap: "0.75rem",
        padding: "2rem",
        textAlign: "center",
      }}
    >
      <h1 style={{ margin: 0, fontSize: "2.5rem" }}>Smart Campus</h1>
      <p style={{ margin: 0, opacity: 0.75 }}>Frontend service is up and running.</p>
      <p style={{ margin: 0, opacity: 0.6, fontSize: "0.9rem" }}>
        API: <a style={{ color: "#7aa2ff" }} href={`${API_URL}/api/v1/health`}>{API_URL}</a>
      </p>
    </main>
  );
}
