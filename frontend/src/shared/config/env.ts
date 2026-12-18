const configuredApiUrl = (import.meta.env.VITE_API_URL ?? '').trim();

export const env = {
  // Same-origin API base by default; normalize trailing slashes at use sites
  API_URL: configuredApiUrl === '' ? '/api' : configuredApiUrl,
};
