const DEFAULT_GOOGLE_CLIENT_ID = import.meta.env.PROD
  ? "675157891879-ufpn2fmb16n6qkq7qjjeclre6eaem085.apps.googleusercontent.com"
  : "";

const DEFAULT_API_BASE_URL = import.meta.env.PROD
  ? "/api/v1"
  : "http://localhost:8000/api/v1";

export const config = {
  // Public OAuth client ID for Google sign-in. It is not a secret. The client secret is never used here.
  googleClientId: import.meta.env.VITE_GOOGLE_CLIENT_ID || DEFAULT_GOOGLE_CLIENT_ID,
  apiBaseUrl: import.meta.env.VITE_API_BASE_URL || DEFAULT_API_BASE_URL,
};
