const GOOGLE_GSI_SRC = 'https://accounts.google.com/gsi/client';
let gsiScriptPromise = null;

export function loadGoogleIdentityScript() {
  if (
    typeof window !== 'undefined' &&
    window.google &&
    window.google.accounts &&
    window.google.accounts.oauth2
  ) {
    return Promise.resolve();
  }
  if (typeof document === 'undefined') {
    return Promise.reject(new Error('Google Sign-In requires a browser environment.'));
  }
  if (gsiScriptPromise) {
    return gsiScriptPromise;
  }

  gsiScriptPromise = new Promise((resolve, reject) => {
    const existing = document.querySelector(`script[src="${GOOGLE_GSI_SRC}"]`);
    if (existing) {
      if (
        window.google &&
        window.google.accounts &&
        window.google.accounts.oauth2
      ) {
        resolve();
        return;
      }
      existing.addEventListener('load', () => resolve(), { once: true });
      existing.addEventListener(
        'error',
        () => {
          gsiScriptPromise = null;
          reject(new Error('Failed to load Google Sign-In script.'));
        },
        { once: true }
      );
      return;
    }

    const script = document.createElement('script');
    script.src = GOOGLE_GSI_SRC;
    script.async = true;
    script.defer = true;
    script.onload = () => resolve();
    script.onerror = () => {
      gsiScriptPromise = null;
      reject(new Error('Failed to load Google Sign-In script.'));
    };
    document.head.appendChild(script);
  });

  return gsiScriptPromise;
}

export async function requestGoogleAccessToken(clientId) {
  const cleanedId = typeof clientId === 'string' ? clientId.trim() : '';
  if (!cleanedId) {
    throw new Error(
      'Google Sign-In is not configured yet. Set GOOGLE_OAUTH_CLIENT_ID in backend/.env to enable it.'
    );
  }

  await loadGoogleIdentityScript();

  const oauth2 =
    typeof window !== 'undefined' &&
    window.google &&
    window.google.accounts &&
    window.google.accounts.oauth2;
  if (!oauth2 || typeof oauth2.initTokenClient !== 'function') {
    throw new Error('Google Sign-In client could not be initialized.');
  }

  return new Promise((resolve, reject) => {
    let settled = false;
    const tokenClient = oauth2.initTokenClient({
      client_id: cleanedId,
      scope: 'openid email profile',
      callback: (response) => {
        if (settled) {
          return;
        }
        settled = true;
        if (!response || response.error) {
          reject(
            new Error(
              (response && (response.error_description || response.error)) ||
                'Google sign-in was cancelled.'
            )
          );
          return;
        }
        if (!response.access_token) {
          reject(new Error('Google did not return an access token.'));
          return;
        }
        resolve(response.access_token);
      },
      error_callback: (err) => {
        if (settled) {
          return;
        }
        settled = true;
        const msg =
          err && err.type === 'popup_closed'
            ? 'Google sign-in popup was closed before completing.'
            : 'Unable to open Google sign-in popup.';
        reject(new Error(msg));
      },
    });

    tokenClient.requestAccessToken({ prompt: 'select_account' });
  });
}
