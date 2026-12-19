export default function LoadingSpinner({ label = "Loading" }) {
  return (
    <div className="loading-spinner" role="status">
      <span className="sr-only">{label}</span>
    </div>
  );
}
