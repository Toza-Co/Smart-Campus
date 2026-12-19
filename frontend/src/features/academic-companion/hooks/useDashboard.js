import { useEffect, useState } from "react";

import { useAuth } from "../../../context/AuthContext";
import { getDashboard } from "../services/dashboardApi";

/**
 * Loads the signed-in student's dashboard. Returns { data, loading, error }.
 * `data` stays null when nobody is signed in so pages can fall back to sample data.
 */
export default function useDashboard() {
  const { studentId, logout } = useAuth();
  // The result is tagged with the student it belongs to, so a stale result
  // (after sign-out / another sign-in) is never shown and loading is derived.
  const [result, setResult] = useState({ studentId: null, data: null, error: null });

  useEffect(() => {
    if (!studentId) return undefined;

    let cancelled = false;

    getDashboard()
      .then((data) => {
        if (!cancelled) setResult({ studentId, data, error: null });
      })
      .catch((error) => {
        if (cancelled) return;
        // The stored ID is no longer accepted: drop it so the user can log in again.
        if (error?.status === 401) logout();
        setResult({ studentId, data: null, error });
      });

    return () => {
      cancelled = true;
    };
  }, [studentId, logout]);

  if (!studentId || result.studentId !== studentId) {
    return { data: null, loading: Boolean(studentId), error: null };
  }
  return { data: result.data, loading: false, error: result.error };
}
