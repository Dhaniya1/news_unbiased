function resolveApiBaseUrl() {
  if (process.env.REACT_APP_API_URL) {
    return process.env.REACT_APP_API_URL.replace(/\/+$/, '');
  }
  if (process.env.NODE_ENV === 'development') {
    return 'http://127.0.0.1:8000';
  }
  return '';
}

const API_BASE_URL = resolveApiBaseUrl();

function formatApiErrorDetail(detail) {
  if (typeof detail === 'string' && detail.trim()) {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    return detail
      .map((item) => (item && item.msg ? item.msg : JSON.stringify(item)))
      .join('; ');
  }
  return null;
}

async function requestJson(url, options) {
  const response = await fetch(url, {
    credentials: 'omit',
    ...options,
    headers: {
      Accept: 'application/json',
      ...(options && options.headers ? options.headers : {}),
    },
  });

  let data = null;
  try {
    data = await response.json();
  } catch (err) {
    data = null;
  }

  if (!response.ok) {
    const detail = data && formatApiErrorDetail(data.detail);
    const error = new Error(detail || `Request failed with status ${response.status}.`);
    error.status = response.status;
    throw error;
  }

  return data;
}

function appendFilterParams(params, filters) {
  if (!filters || typeof filters !== 'object') {
    return;
  }
  if (Array.isArray(filters.publishers) && filters.publishers.length > 0) {
    params.set('publishers', filters.publishers.join(','));
  }
  if (filters.country) {
    params.set('country', String(filters.country));
  }
  if (filters.dateRange) {
    params.set('date_range', String(filters.dateRange));
  }
  if (filters.dateFrom) {
    params.set('date_from', String(filters.dateFrom));
  }
  if (filters.dateTo) {
    params.set('date_to', String(filters.dateTo));
  }
  if (filters.hasImage) {
    params.set('has_image', 'true');
  }
  if (filters.hasAnalysis) {
    params.set('has_analysis', 'true');
  }
  if (filters.sort && filters.sort !== 'newest') {
    params.set('sort', String(filters.sort));
  }
}

export async function fetchHomepageFeed({ skip = 0, limit = 15, filters = null, signal } = {}) {
  const params = new URLSearchParams({
    skip: String(skip),
    limit: String(limit),
  });
  appendFilterParams(params, filters);

  return requestJson(`${API_BASE_URL}/homepage?${params.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function searchArticles({ query, skip = 0, limit = 20, filters = null, signal } = {}) {
  const params = new URLSearchParams({
    query: String(query ?? ''),
    skip: String(skip),
    limit: String(limit),
  });
  appendFilterParams(params, filters);

  return requestJson(`${API_BASE_URL}/search?${params.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function fetchCategories({ signal } = {}) {
  return requestJson(`${API_BASE_URL}/categories`, {
    method: 'GET',
    signal,
  });
}

export async function fetchCategoryArticles({
  category,
  skip = 0,
  limit = 15,
  sort = 'newest',
  filters = null,
  signal,
} = {}) {
  const params = new URLSearchParams({
    skip: String(skip),
    limit: String(limit),
    sort: String((filters && filters.sort) || sort || 'newest'),
  });
  appendFilterParams(params, filters);

  return requestJson(
    `${API_BASE_URL}/categories/${encodeURIComponent(category)}/articles?${params.toString()}`,
    {
      method: 'GET',
      signal,
    }
  );
}

export async function analyzeArticle({
  article,
  articleId,
  force = false,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};

  if (article && article.link) {
    return requestJson(`${API_BASE_URL}/articles/analyze`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...headers,
      },
      body: JSON.stringify({
        title: article.title || null,
        link: article.link,
        published: article.published || null,
        content: article.content || null,
        img_url: article.img_url || null,
        force: Boolean(force),
      }),
      signal,
    });
  }

  const query = force ? '?force=true' : '';
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/analyze${query}`,
    {
      method: 'POST',
      headers,
      signal,
    }
  );
}

export async function fetchArticleAnalysis({
  articleId,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/analysis`,
    {
      method: 'GET',
      headers,
      signal,
    }
  );
}

export async function compareArticle({
  article,
  articleId,
  force = false,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};

  if (article && article.link) {
    return requestJson(`${API_BASE_URL}/articles/compare`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...headers,
      },
      body: JSON.stringify({
        title: article.title || null,
        link: article.link,
        published: article.published || null,
        content: article.content || null,
        img_url: article.img_url || null,
        force: Boolean(force),
      }),
      signal,
    });
  }

  const query = force ? '?force=true' : '';
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/compare${query}`,
    {
      method: 'POST',
      headers,
      signal,
    }
  );
}

export async function fetchArticleComparison({
  articleId,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/comparison`,
    {
      method: 'GET',
      headers,
      signal,
    }
  );
}

export async function factCheckArticle({
  article,
  articleId,
  force = false,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};

  if (article && article.link) {
    return requestJson(`${API_BASE_URL}/articles/fact-check`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        ...headers,
      },
      body: JSON.stringify({
        title: article.title || null,
        link: article.link,
        published: article.published || null,
        content: article.content || null,
        img_url: article.img_url || null,
        force: Boolean(force),
      }),
      signal,
    });
  }

  const query = force ? '?force=true' : '';
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/fact-check${query}`,
    {
      method: 'POST',
      headers,
      signal,
    }
  );
}

export async function fetchArticleFactCheck({
  articleId,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/fact-check`,
    {
      method: 'GET',
      headers,
      signal,
    }
  );
}

export async function generateAudioBriefing({
  durationType = 'standard',
  force = false,
  token = null,
  signal,
} = {}) {
  const headers = token
    ? {
        'Content-Type': 'application/json',
        Authorization: `Bearer ${token}`,
      }
    : { 'Content-Type': 'application/json' };
  return requestJson(`${API_BASE_URL}/briefings/generate`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      duration_type: durationType,
      force: Boolean(force),
    }),
    signal,
  });
}

export async function fetchLatestAudioBriefing({
  durationType = null,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const query = durationType
    ? `?duration_type=${encodeURIComponent(durationType)}`
    : '';
  return requestJson(`${API_BASE_URL}/briefings/latest${query}`, {
    method: 'GET',
    headers,
    signal,
  });
}

export async function fetchAudioBriefingById({
  briefingId,
  token = null,
  signal,
} = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/briefings/${encodeURIComponent(briefingId)}`,
    {
      method: 'GET',
      headers,
      signal,
    }
  );
}

export async function fetchArticleImages({ ids = [], links = [], signal } = {}) {
  const cleanIds = Array.isArray(ids) ? ids.filter((id) => id != null) : [];
  const cleanLinks = Array.isArray(links)
    ? links.filter((link) => typeof link === 'string' && link.trim())
    : [];

  if (cleanIds.length === 0 && cleanLinks.length === 0) {
    return { images: {}, images_by_link: {} };
  }

  const params = new URLSearchParams();
  if (cleanIds.length > 0) {
    params.set('ids', cleanIds.join(','));
  }
  cleanLinks.forEach((link) => {
    params.append('links', link);
  });

  return requestJson(`${API_BASE_URL}/articles/images?${params.toString()}`, {
    method: 'GET',
    signal,
  });
}

export async function signupUser({ name, email, password } = {}) {
  return requestJson(`${API_BASE_URL}/auth/signup`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name: name || '', email, password }),
  });
}

export async function loginUser({ email, password } = {}) {
  return requestJson(`${API_BASE_URL}/auth/login`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
}

export async function fetchAuthConfig({ signal } = {}) {
  return requestJson(`${API_BASE_URL}/auth/config`, {
    method: 'GET',
    signal,
  });
}

export async function authenticateWithGoogle({
  credential = null,
  accessToken = null,
  signal,
} = {}) {
  return requestJson(`${API_BASE_URL}/auth/google`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      credential: credential || null,
      access_token: accessToken || null,
    }),
    signal,
  });
}

export async function fetchCurrentUser({ token, signal } = {}) {
  return requestJson(`${API_BASE_URL}/auth/me`, {
    method: 'GET',
    headers: { Authorization: `Bearer ${token}` },
    signal,
  });
}

export async function saveGoogleApiKey({ token, googleApiKey } = {}) {
  return requestJson(`${API_BASE_URL}/auth/api-key`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${token}`,
    },
    body: JSON.stringify({ google_api_key: googleApiKey }),
  });
}

export async function deleteGoogleApiKey({ token } = {}) {
  return requestJson(`${API_BASE_URL}/auth/api-key`, {
    method: 'DELETE',
    headers: { Authorization: `Bearer ${token}` },
  });
}

export async function fetchArticleCoverage({ article, force = false, signal } = {}) {
  return requestJson(`${API_BASE_URL}/articles/coverage`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      title: article.title || null,
      link: article.link,
      published: article.published || null,
      content: article.content || null,
      img_url: article.img_url || null,
      source: article.source || null,
      force: Boolean(force),
    }),
    signal,
  });
}

export async function fetchOrGenerateTimeline({
  article,
  generateContext = false,
  force = false,
  token = null,
  signal,
} = {}) {
  const headers = {
    'Content-Type': 'application/json',
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
  return requestJson(`${API_BASE_URL}/articles/timeline`, {
    method: 'POST',
    headers,
    body: JSON.stringify({
      title: article.title || null,
      link: article.link,
      published: article.published || null,
      content: article.content || null,
      img_url: article.img_url || null,
      source: article.source || null,
      generate_context: Boolean(generateContext),
      force: Boolean(force),
    }),
    signal,
  });
}

export async function fetchTimelineById({ articleId, token = null, signal } = {}) {
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  return requestJson(
    `${API_BASE_URL}/articles/${encodeURIComponent(articleId)}/timeline`,
    {
      method: 'GET',
      headers,
      signal,
    }
  );
}
