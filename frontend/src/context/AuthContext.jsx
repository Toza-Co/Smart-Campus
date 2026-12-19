import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useState,
} from "react";

import {
  getStoredStudentId,
  setStoredStudentId,
} from "../services/api";

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(() => {
    const studentId = getStoredStudentId();
    return studentId ? { studentId } : null;
  });

  // Temporary student-ID-only login (backend AUTH_MODE=dev). The ID identifies
  // the student; it is not a credential.
  const login = useCallback((studentId) => {
    setStoredStudentId(studentId);
    setUser({ studentId });
  }, []);

  const logout = useCallback(() => {
    setStoredStudentId(null);
    setUser(null);
  }, []);

  const value = useMemo(
    () => ({
      user,
      studentId: user?.studentId ?? null,
      isAuthenticated: Boolean(user),
      setUser,
      login,
      logout,
    }),
    [user, login, logout]
  );

  return (
    <AuthContext.Provider value={value}>
      {children}
    </AuthContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components
export function useAuth() {
  const context = useContext(AuthContext);

  if (!context) {
    throw new Error("useAuth must be used inside AuthProvider");
  }

  return context;
}
