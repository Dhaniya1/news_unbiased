import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import App from './App';

jest.mock(
  '@vercel/analytics/react',
  () => ({ Analytics: () => null }),
  { virtual: true }
);

function jsonResponse(payload, { ok = true, status = 200 } = {}) {
  return {
    ok,
    status,
    json: async () => payload,
  };
}

function emptyHomepagePayload() {
  return {
    query: 'Top Stories',
    new_articles_saved: 0,
    total_articles: 0,
    skip: 0,
    limit: 15,
    articles: [],
    stale: false,
    cached: false,
  };
}

describe('News Unbiased RSS-first frontend integration', () => {
  beforeEach(() => {
    jest.restoreAllMocks();
    window.localStorage.clear();
    window.history.replaceState(null, '', '/');
  });

  test('switches between light and dark mode and persists preference', async () => {
    jest
      .spyOn(global, 'fetch')
      .mockResolvedValue(jsonResponse(emptyHomepagePayload()));

    render(<App />);

    const appRoot = document.querySelector('.App');
    expect(appRoot).toHaveAttribute('data-theme', 'light');

    // Light/dark switch lives inside the user menu options rather than directly in the header
    expect(screen.queryByRole('button', { name: /switch to dark mode/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    const toggle = screen.getByRole('button', { name: /switch to dark mode/i });
    fireEvent.click(toggle);

    expect(appRoot).toHaveAttribute('data-theme', 'dark');
    expect(document.documentElement).toHaveAttribute('data-theme', 'dark');
    expect(window.localStorage.getItem('news_unbiased_theme')).toBe('dark');

    fireEvent.click(screen.getByRole('button', { name: /switch to light mode/i }));
    expect(appRoot).toHaveAttribute('data-theme', 'light');
    expect(window.localStorage.getItem('news_unbiased_theme')).toBe('light');
  });

  test('loads RSS-first homepage automatically, paginates homepage, and validates blank query', async () => {
    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 20,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Homepage Top Story - Reuters',
              link: 'https://news.google.com/rss/articles/top1',
              published: '2026-12-17T08:00:00Z',
              content: 'Top headline summary.',
              img_url: 'https://cdn.example.com/top1.jpg',
              source: 'Reuters',
            },
          ],
          stale: false,
          cached: true,
        });
      }
      if (url === '/homepage?skip=15&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 20,
          skip: 15,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Homepage Page 2 Story - AP',
              link: 'https://news.google.com/rss/articles/top2',
              published: '2026-12-16T18:00:00Z',
              content: 'Page 2 headline.',
              img_url: null,
              source: 'AP',
            },
          ],
          stale: false,
          cached: true,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Homepage Top Story - Reuters')).toBeInTheDocument();
    });
    expect(screen.queryByText(/Cached RSS feed|Live RSS feed|Cached fallback feed/i)).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/per page/i)).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /next/i }));

    await waitFor(() => {
      expect(screen.getByText('Homepage Page 2 Story - AP')).toBeInTheDocument();
    });

    // Blank search validation does not invoke /search
    const callsBeforeBlankSearch = fetchSpy.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));
    expect(screen.getByRole('alert')).toHaveTextContent(/please enter a search query/i);
    expect(fetchSpy).toHaveBeenCalledTimes(callsBeforeBlankSearch);
  });

  test('searches backend with limit=15, posts article to /articles/analyze, and shows AI panel', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-user-token');

    let resolveSearch;
    const searchPromise = new Promise((resolve) => {
      resolveSearch = resolve;
    });

    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation((url, options) => {
      if (url === '/auth/me') {
        return Promise.resolve(
          jsonResponse({
            id: 1,
            name: 'Meera',
            email: 'meera@example.com',
            has_google_api_key: true,
            google_api_key_hint: '••••1234',
          })
        );
      }
      if (url === '/homepage?skip=0&limit=15') {
        return Promise.resolve(jsonResponse(emptyHomepagePayload()));
      }
      if (url === '/search?query=India&skip=0&limit=15') {
        return searchPromise;
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        return Promise.resolve(
          jsonResponse({
            article_id: 10,
            status: 'completed',
            summary: 'India posted stronger quarterly manufacturing growth.',
            bias_leaning: 'Center-Left',
            bias_leaning_score: -25,
            bias_score: 28,
            bias_explanation: 'Mostly factual reporting with mild policy framing.',
            key_indicators: ['Official statistics', 'Analyst quotes'],
            analysis_source: 'full_article',
            cached: true,
          })
        );
      }
      return Promise.resolve(jsonResponse({ images: {}, images_by_link: {} }));
    });

    render(<App />);

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledWith(
        '/auth/me',
        expect.objectContaining({ method: 'GET' })
      );
    });

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'India' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    expect(screen.getByRole('status')).toHaveTextContent(/fetching articles/i);

    resolveSearch(
      jsonResponse({
        query: 'India',
        new_articles_saved: 0,
        total_articles: 2,
        skip: 0,
        limit: 15,
        articles: [
          {
            id: null,
            title: 'India economy expands - Reuters',
            link: 'https://news.google.com/rss/articles/10',
            published: '2026-12-16T08:30:00Z',
            content: 'Growth update.',
            img_url: 'https://cdn.example.com/india.jpg',
          },
          {
            id: null,
            title: 'Clean energy investments rise',
            link: 'https://www.bbc.com/news/energy',
            published: '2026-12-15T10:00:00Z',
            content: 'Energy report without embedded image.',
          },
        ],
      })
    );

    await waitFor(() => {
      expect(screen.getByText('India economy expands - Reuters')).toBeInTheDocument();
    });

    expect(screen.queryByText(/read original article/i)).not.toBeInTheDocument();
    expect(screen.getByText('Reuters')).toBeInTheDocument();
    expect(screen.getByText('bbc.com')).toBeInTheDocument();

    const img = screen.getByRole('img', { name: 'India economy expands - Reuters' });
    expect(img).toHaveAttribute('src', 'https://cdn.example.com/india.jpg');

    fireEvent.click(
      screen.getByRole('button', { name: /india economy expands - reuters/i })
    );

    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    const analysisPane = screen.getByRole('complementary', {
      name: /india economy expands - reuters/i,
    });
    expect(analysisPane).toBeInTheDocument();

    await waitFor(() => {
      expect(
        screen.getByText('India posted stronger quarterly manufacturing growth.')
      ).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      '/articles/analyze',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-user-token',
        }),
      })
    );
    expect(screen.getByText(/Center-Left \(-25\)/i)).toBeInTheDocument();
    expect(screen.getByText(/28% \(Low Bias\)/i)).toBeInTheDocument();
    expect(screen.getByText('Official statistics')).toBeInTheDocument();

    const visitButton = screen.getByRole('link', { name: /visit article/i });
    expect(visitButton).toHaveAttribute('href', 'https://news.google.com/rss/articles/10');
    expect(visitButton).toHaveAttribute('target', '_blank');

    fireEvent.click(screen.getByRole('button', { name: /close analysis panel/i }));
    expect(
      screen.queryByRole('complementary', {
        name: /india economy expands - reuters/i,
      })
    ).not.toBeInTheDocument();
  });

  test('paginates /search with skip and default limit=15', async () => {
    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse(emptyHomepagePayload());
      }
      if (url === '/search?query=India&skip=0&limit=15') {
        return jsonResponse({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 25,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Page 1 article - Example',
              link: 'https://example.com/25',
              published: '2026-12-16T08:00:00Z',
              content: 'Page 1.',
              img_url: 'https://cdn.example.com/p1.jpg',
            },
          ],
        });
      }
      if (url === '/search?query=India&skip=15&limit=15') {
        return jsonResponse({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 25,
          skip: 15,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Page 2 article - Example',
              link: 'https://example.com/5',
              published: '2026-12-14T08:00:00Z',
              content: 'Page 2.',
              img_url: 'https://cdn.example.com/p2.jpg',
            },
          ],
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'India' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    await waitFor(() => {
      expect(screen.getByText('Page 1 article - Example')).toBeInTheDocument();
    });

    const prevButton = screen.getByRole('button', { name: /previous/i });
    const nextButton = screen.getByRole('button', { name: /next/i });
    expect(prevButton).toBeDisabled();
    expect(nextButton).toBeEnabled();
    expect(screen.getByText(/page 1 of 2/i)).toBeInTheDocument();

    fireEvent.click(nextButton);

    await waitFor(() => {
      expect(screen.getByText('Page 2 article - Example')).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      '/search?query=India&skip=15&limit=15',
      expect.objectContaining({ method: 'GET' })
    );
    expect(screen.getByText(/page 2 of 2/i)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /previous/i })).toBeEnabled();
    expect(screen.getByRole('button', { name: /next/i })).toBeDisabled();
  });

  test('renders empty-result and error states with retry', async () => {
    let searchAttempt = 0;
    jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse(emptyHomepagePayload());
      }
      if (url === '/search?query=obscure&skip=0&limit=15') {
        searchAttempt += 1;
        if (searchAttempt === 1) {
          return jsonResponse(
            { detail: 'Database error while retrieving articles.' },
            { ok: false, status: 500 }
          );
        }
        return jsonResponse({
          query: 'obscure',
          new_articles_saved: 0,
          total_articles: 0,
          skip: 0,
          limit: 15,
          articles: [],
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'obscure' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        'Database error while retrieving articles.'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: /retry/i }));

    await waitFor(() => {
      expect(screen.getByText(/no articles found for/i)).toBeInTheDocument();
    });
    expect(searchAttempt).toBe(2);
  });

  test('polls background images by article links when database id is null', async () => {
    jest.useFakeTimers();

    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Delayed RSS image article',
              link: 'https://example.com/rss-77',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: null,
            },
          ],
          stale: false,
          cached: false,
        });
      }
      if (url.startsWith('/articles/images?')) {
        return jsonResponse({
          images: {},
          images_by_link: {
            'https://example.com/rss-77': 'https://cdn.example.com/77.jpg',
          },
        });
      }
      return jsonResponse({});
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Delayed RSS image article')).toBeInTheDocument();
    });
    expect(
      screen.queryByRole('img', { name: 'Delayed RSS image article' })
    ).not.toBeInTheDocument();

    jest.advanceTimersByTime(2100);

    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Delayed RSS image article' })
      ).toHaveAttribute('src', 'https://cdn.example.com/77.jpg');
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      '/articles/images?links=https%3A%2F%2Fexample.com%2Frss-77',
      expect.objectContaining({ method: 'GET' })
    );

    jest.useRealTimers();
  });

  test('handles async pending -> polling -> completed flow, prevents duplicate clicks, and shows limited-source notice', async () => {
    jest.useFakeTimers();
    window.localStorage.setItem('news_unbiased_token', 'jwt-async-token');

    let analyzePostCount = 0;
    let pollCount = 0;

    jest.spyOn(global, 'fetch').mockImplementation(async (url, options) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 5,
          name: 'Aria',
          email: 'aria@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••1234',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Central Bank Holds Rates - Bloomberg',
              link: 'https://bloomberg.example.com/rates',
              published: '2026-12-17T08:00:00Z',
              content: 'Rates stayed unchanged.',
              img_url: 'https://cdn.example.com/rates.jpg',
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        analyzePostCount += 1;
        return jsonResponse(
          {
            article_id: 42,
            status: 'pending',
            analysis_version: 1,
            cached: false,
          },
          { status: 202 }
        );
      }
      if (url === '/articles/42/analysis') {
        pollCount += 1;
        if (pollCount === 1) {
          return jsonResponse({ article_id: 42, status: 'pending' });
        }
        return jsonResponse({
          article_id: 42,
          status: 'completed',
          summary: 'The central bank left policy rates unchanged.',
          bias_leaning: 'Center',
          bias_leaning_score: 0,
          bias_score: 14,
          bias_explanation: 'Neutral economic reporting.',
          key_indicators: ['Official release'],
          analysis_source: 'rss_snippet',
          cached: false,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Central Bank Holds Rates - Bloomberg')).toBeInTheDocument();
    });

    const cardButton = screen.getByRole('button', {
      name: /Central Bank Holds Rates - Bloomberg/i,
    });

    // Clicking twice rapidly while pending must not send duplicate POST requests
    fireEvent.click(cardButton);
    fireEvent.click(cardButton);

    await waitFor(() => {
      expect(screen.getByRole('status')).toHaveTextContent(
        /extracting article & generating ai analysis/i
      );
    });
    expect(analyzePostCount).toBe(1);

    await act(async () => {
      jest.advanceTimersByTime(1100);
      await Promise.resolve();
      await Promise.resolve();
    });
    await act(async () => {
      jest.advanceTimersByTime(1100);
      await Promise.resolve();
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(
        screen.getByText('The central bank left policy rates unchanged.')
      ).toBeInTheDocument();
    });

    expect(
      screen.getByText(/limited source material: full article extraction was unavailable/i)
    ).toBeInTheDocument();

    jest.useRealTimers();
  });

  test('allows signed-in user without API key to read cached analysis and surfaces failed retry', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-no-key');

    let attempt = 0;
    jest.spyOn(global, 'fetch').mockImplementation(async (url, options) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 7,
          name: 'Dev',
          email: 'dev@example.com',
          has_google_api_key: false,
          google_api_key_hint: null,
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 2,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Cached Policy Story - Reuters',
              link: 'https://example.com/cached-story',
              published: '2026-12-17T08:00:00Z',
              content: 'Snippet.',
              img_url: 'https://cdn.example.com/c.jpg',
            },
            {
              id: null,
              title: 'Uncached Story - BBC',
              link: 'https://example.com/uncached-story',
              published: '2026-12-17T07:00:00Z',
              content: 'Snippet 2.',
              img_url: 'https://cdn.example.com/u.jpg',
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        const body = JSON.parse(options.body);
        if (body.link === 'https://example.com/cached-story') {
          return jsonResponse({
            article_id: 50,
            status: 'completed',
            summary: 'Previously analyzed policy summary.',
            bias_leaning: 'Center',
            bias_leaning_score: 0,
            bias_score: 12,
            bias_explanation: 'Balanced.',
            key_indicators: ['Balanced sources'],
            analysis_source: 'full_article',
            cached: true,
          });
        }
        attempt += 1;
        if (attempt === 1) {
          return jsonResponse(
            {
              detail:
                'No Google API key configured for your account. Add your Google API key in your profile menu to analyze articles.',
            },
            { ok: false, status: 403 }
          );
        }
        return jsonResponse({
          article_id: 51,
          status: 'failed',
          error_message: 'Gemini quota exceeded.',
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByText('Cached Policy Story - Reuters')).toBeInTheDocument();
    });

    // Cached analysis opens cleanly even without a user API key
    fireEvent.click(
      screen.getByRole('button', { name: /Cached Policy Story - Reuters/i })
    );
    await waitFor(() => {
      expect(screen.getByText('Previously analyzed policy summary.')).toBeInTheDocument();
    });

    // Uncached article without key prompts with Add Google API Key + Retry
    fireEvent.click(screen.getByRole('button', { name: /Uncached Story - BBC/i }));
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent(
        /no google api key configured/i
      );
    });
    expect(
      screen.getByRole('button', { name: 'Add Google API Key' })
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Gemini quota exceeded.');
    });
  });

  test('account icon lets user create account, save Google API key, and analyze with JWT', async () => {
    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(async (url, options) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse(emptyHomepagePayload());
      }
      if (url === '/auth/signup') {
        return jsonResponse({
          access_token: 'jwt-token-123',
          token_type: 'bearer',
          user: {
            id: 5,
            name: 'Priya Nair',
            email: 'priya@example.com',
            has_google_api_key: false,
            google_api_key_hint: null,
          },
        });
      }
      if (url === '/auth/api-key' && options.method === 'PUT') {
        return jsonResponse({
          id: 5,
          name: 'Priya Nair',
          email: 'priya@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••9876',
        });
      }
      if (url === '/categories/india/articles?skip=0&limit=15&sort=newest') {
        return jsonResponse({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Clean Energy Milestone',
              link: 'https://example.com/88',
              published: '2026-12-16T08:00:00Z',
              content: 'Solar capacity reached a new milestone.',
              img_url: 'https://cdn.example.com/88.jpg',
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        return jsonResponse({
          article_id: 88,
          status: 'completed',
          summary: 'Solar generation grew significantly this quarter.',
          bias_score: 18,
          bias_leaning: 'Center',
          bias_leaning_score: 0,
          bias_explanation: 'Neutral statistical coverage.',
          analysis_source: 'full_article',
          cached: false,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Add Google API Key')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
    fireEvent.change(screen.getByLabelText('Name'), {
      target: { value: 'Priya Nair' },
    });
    fireEvent.change(screen.getByLabelText('Email'), {
      target: { value: 'priya@example.com' },
    });
    fireEvent.change(screen.getByLabelText('Password'), {
      target: { value: 'password123' },
    });
    fireEvent.submit(
      screen.getByRole('button', { name: 'Create account', hidden: false })
    );

    await waitFor(() => {
      expect(window.localStorage.getItem('news_unbiased_token')).toBe(
        'jwt-token-123'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Priya Nair')).toBeInTheDocument();
    expect(screen.getByText('How to get a Gemini API key')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Add Google API Key' }));
    expect(
      screen.getByText(/Where to find or create your Gemini API key/i)
    ).toBeInTheDocument();
    const aiStudioLink = screen.getAllByRole('link', { name: /google ai studio/i })[0];
    expect(aiStudioLink).toHaveAttribute('href', 'https://aistudio.google.com/apikey');
    expect(aiStudioLink).toHaveAttribute('target', '_blank');
    fireEvent.change(screen.getByLabelText('Google API Key'), {
      target: { value: 'AIzaSyTest9876' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save key' }));

    await waitFor(() => {
      expect(screen.getByText('Google API Key (••••9876)')).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      '/auth/api-key',
      expect.objectContaining({
        method: 'PUT',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-token-123',
        }),
      })
    );

    fireEvent.click(screen.getByRole('button', { name: 'India' }));

    await waitFor(() => {
      expect(screen.getByText('Clean Energy Milestone')).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole('button', { name: /Clean Energy Milestone/i })
    );

    await waitFor(() => {
      expect(
        screen.getByText('Solar generation grew significantly this quarter.')
      ).toBeInTheDocument();
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      '/articles/analyze',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer jwt-token-123',
        }),
      })
    );

    fireEvent.mouseDown(document.body);
    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    fireEvent.click(screen.getByRole('button', { name: 'Log out' }));
    expect(window.localStorage.getItem('news_unbiased_token')).toBeNull();
  });

  test('restores authenticated user from stored JWT token on mount', async () => {
    window.localStorage.setItem('news_unbiased_token', 'stored-jwt-456');

    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 9,
          name: 'Kabir',
          email: 'kabir@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••4321',
        });
      }
      return jsonResponse(emptyHomepagePayload());
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Account menu' })).toHaveClass(
        'is-signed-in'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
    expect(screen.getByText('Kabir')).toBeInTheDocument();
    expect(screen.getByText('Google API Key (••••4321)')).toBeInTheDocument();
  });

  test('blocks unsafe credential URLs and clears session on 401 expiration', async () => {
    window.localStorage.setItem('news_unbiased_token', 'expiring-jwt');

    jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 12,
          name: 'Sam',
          email: 'sam@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••0000',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse(emptyHomepagePayload());
      }
      if (url === '/categories/india/articles?skip=0&limit=15&sort=newest') {
        return jsonResponse({
          query: 'India',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Suspicious Link Story',
              link: 'https://user:pass@evil.example.com/phish',
              published: '2026-12-16T08:00:00Z',
              content: '<img src="javascript:alert(1)" />',
              img_url: 'https://user:pass@evil.example.com/img.png',
            },
          ],
        });
      }
      if (url === '/articles/analyze') {
        return jsonResponse({ detail: 'Token has expired.' }, { ok: false, status: 401 });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Account menu' })).toHaveClass(
        'is-signed-in'
      );
    });

    fireEvent.click(screen.getByRole('button', { name: 'India' }));
    await waitFor(() => {
      expect(screen.getByText('Suspicious Link Story')).toBeInTheDocument();
    });

    expect(
      screen.queryByRole('img', { name: 'Suspicious Link Story' })
    ).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: /Suspicious Link Story/i })
    );

    await waitFor(() => {
      expect(window.localStorage.getItem('news_unbiased_token')).toBeNull();
    });
    expect(screen.queryByRole('link', { name: /visit article/i })).not.toBeInTheDocument();
  });

  test('polls beyond 5s for slow backfill and resets transient image failure on fresh search', async () => {
    jest.useFakeTimers();

    let imagePollAttempt = 0;
    let searchAttempt = 0;
    jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse(emptyHomepagePayload());
      }
      if (url === '/search?query=Climate&skip=0&limit=15') {
        searchAttempt += 1;
        return jsonResponse({
          query: 'Climate',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Solar Microgrid Expansion',
              link: 'https://example.com/78',
              published: '2026-12-16T08:00:00Z',
              content: 'Summary',
              img_url: searchAttempt > 1 ? 'https://cdn.example.com/78.jpg' : null,
            },
          ],
        });
      }
      if (url.startsWith('/articles/images?')) {
        imagePollAttempt += 1;
        if (imagePollAttempt < 3) {
          return jsonResponse({ images: {}, images_by_link: {} });
        }
        return jsonResponse({
          images: {},
          images_by_link: {
            'https://example.com/78': 'https://cdn.example.com/78.jpg',
          },
        });
      }
      return jsonResponse({});
    });

    render(<App />);

    fireEvent.change(screen.getByLabelText(/search news topics/i), {
      target: { value: 'Climate' },
    });
    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));
    await waitFor(() => {
      expect(screen.getByText('Solar Microgrid Expansion')).toBeInTheDocument();
    });

    await act(async () => {
      jest.advanceTimersByTime(4600);
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(imagePollAttempt).toBe(2);
    });
    expect(
      screen.queryByRole('img', { name: 'Solar Microgrid Expansion' })
    ).not.toBeInTheDocument();

    await act(async () => {
      jest.advanceTimersByTime(3000);
      await Promise.resolve();
      await Promise.resolve();
    });
    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
      ).toHaveAttribute('src', 'https://cdn.example.com/78.jpg');
    });

    fireEvent.error(
      screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
    );
    expect(
      screen.queryByRole('img', { name: 'Solar Microgrid Expansion' })
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^search$/i }));
    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Solar Microgrid Expansion' })
      ).toHaveAttribute('src', 'https://cdn.example.com/78.jpg');
    });

    jest.useRealTimers();
  });

  test('renders already-cached complete images immediately without staying hidden', async () => {
    const completeDescriptor = Object.getOwnPropertyDescriptor(
      HTMLImageElement.prototype,
      'complete'
    );
    const widthDescriptor = Object.getOwnPropertyDescriptor(
      HTMLImageElement.prototype,
      'naturalWidth'
    );

    Object.defineProperty(HTMLImageElement.prototype, 'complete', {
      configurable: true,
      get: () => true,
    });
    Object.defineProperty(HTMLImageElement.prototype, 'naturalWidth', {
      configurable: true,
      get: () => 320,
    });

    try {
      jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
        if (url === '/homepage?skip=0&limit=15') {
          return jsonResponse(emptyHomepagePayload());
        }
        if (url === '/categories/india/articles?skip=0&limit=15&sort=newest') {
          return jsonResponse({
            query: 'India',
            new_articles_saved: 0,
            total_articles: 1,
            skip: 0,
            limit: 15,
            articles: [
              {
                id: null,
                title: 'Cached Photo Headline',
                link: 'https://example.com/81',
                published: '2026-12-16T08:00:00Z',
                content: 'Summary',
                img_url: 'https://cdn.example.com/81.jpg',
              },
            ],
          });
        }
        return jsonResponse({ images: {}, images_by_link: {} });
      });

      render(<App />);
      fireEvent.click(screen.getByRole('button', { name: 'India' }));

      await waitFor(() => {
        const img = screen.getByRole('img', { name: 'Cached Photo Headline' });
        expect(img).toHaveClass('is-loaded');
        expect(img).toHaveAttribute('loading', 'eager');
      });
    } finally {
      if (completeDescriptor) {
        Object.defineProperty(
          HTMLImageElement.prototype,
          'complete',
          completeDescriptor
        );
      } else {
        delete HTMLImageElement.prototype.complete;
      }
      if (widthDescriptor) {
        Object.defineProperty(
          HTMLImageElement.prototype,
          'naturalWidth',
          widthDescriptor
        );
      } else {
        delete HTMLImageElement.prototype.naturalWidth;
      }
    }
  });

  test('hides political leaning meter for general news while keeping bias intensity meter', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-general');

    jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 9,
          name: 'Reader',
          email: 'reader@example.com',
          has_google_api_key: true,
          google_api_key_hint: 'AIza...7890',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: '',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Mars Rover Drills New Core Sample - NASA',
              link: 'https://science.example.com/mars',
              published: '2026-12-17T10:00:00Z',
              content: 'The rover collected basaltic rock dust.',
              img_url: null,
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        return jsonResponse({
          article_id: 99,
          status: 'completed',
          summary: 'The Mars rover extracted a new core sample for mineral analysis.',
          is_political: false,
          bias_leaning: null,
          bias_leaning_score: null,
          bias_score: 10,
          bias_explanation: 'Neutral science reporting based on mission telemetry.',
          key_indicators: ['Empirical data'],
          analysis_source: 'full_article',
          cached: true,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    const card = await screen.findByRole('button', {
      name: /Mars Rover Drills New Core Sample/i,
    });
    fireEvent.click(card);

    await waitFor(() => {
      expect(
        screen.getByText(/The Mars rover extracted a new core sample/i)
      ).toBeInTheDocument();
    });

    expect(screen.getByText('Bias Meter')).toBeInTheDocument();
    expect(screen.getByText('Bias Intensity')).toBeInTheDocument();
    expect(screen.getByText(/10% \(Low bias\)/i)).toBeInTheDocument();
    expect(screen.queryByText('Political Leaning')).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Political leaning:/i)).not.toBeInTheDocument();
  });

  test('loads initial viewport images eagerly and below-the-fold images lazily directly from publisher URLs', async () => {
    const manyArticles = Array.from({ length: 8 }, (_, idx) => ({
      id: null,
      title: `Story ${idx + 1}`,
      link: `https://publisher.example.com/story-${idx + 1}`,
      published: '2026-12-17T10:00:00Z',
      content: 'Summary text',
      img_url: `https://cdn.example.com/story-${idx + 1}.jpg`,
    }));

    jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 8,
          skip: 0,
          limit: 15,
          articles: manyArticles,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);

    const firstImg = await screen.findByRole('img', { name: 'Story 1' });
    const eighthImg = await screen.findByRole('img', { name: 'Story 8' });

    expect(firstImg).toHaveAttribute('src', 'https://cdn.example.com/story-1.jpg');
    expect(firstImg).toHaveAttribute('loading', 'eager');
    expect(eighthImg).toHaveAttribute('src', 'https://cdn.example.com/story-8.jpg');
    expect(eighthImg).toHaveAttribute('loading', 'lazy');

    fireEvent.error(eighthImg);
    expect(screen.queryByRole('img', { name: 'Story 8' })).not.toBeInTheDocument();
  });

  test('polls incrementally past 11s for slow images, excludes failed_links, and aborts on navigation', async () => {
    jest.useFakeTimers();

    const pollUrls = [];
    jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 20,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Slow Publisher Story',
              link: 'https://example.com/slow-16s',
              published: '2026-12-17T10:00:00Z',
              content: 'Summary',
              img_url: null,
            },
            {
              id: null,
              title: 'No Image Story',
              link: 'https://example.com/no-image',
              published: '2026-12-17T09:00:00Z',
              content: 'Summary',
              img_url: null,
            },
          ],
        });
      }
      if (url === '/homepage?skip=15&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 20,
          skip: 15,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Page Two Story',
              link: 'https://example.com/page2-1',
              published: '2026-12-16T09:00:00Z',
              content: 'Summary',
              img_url: 'https://cdn.example.com/p2.jpg',
            },
          ],
        });
      }
      if (url.startsWith('/articles/images?')) {
        pollUrls.push(url);
        if (pollUrls.length === 1) {
          // Mark No Image Story failed immediately, keep Slow Publisher Story pending
          return jsonResponse({
            images: {},
            images_by_link: {},
            pending_links: ['https://example.com/slow-16s'],
            failed_links: ['https://example.com/no-image'],
          });
        }
        if (pollUrls.length < 5) {
          return jsonResponse({
            images: {},
            images_by_link: {},
            pending_links: ['https://example.com/slow-16s'],
            failed_links: [],
          });
        }
        return jsonResponse({
          images: {},
          images_by_link: {
            'https://example.com/slow-16s': 'https://cdn.example.com/slow-16s.jpg',
          },
          pending_links: [],
          failed_links: [],
        });
      }
      return jsonResponse({});
    });

    render(<App />);
    await screen.findByText('Slow Publisher Story');

    // Poll 1 at 2s marks no-image failed and keeps slow-16s pending
    await act(async () => {
      jest.advanceTimersByTime(2100);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(pollUrls.length).toBe(1);
    expect(pollUrls[0]).toContain('slow-16s');
    expect(pollUrls[0]).toContain('no-image');

    // Poll 2 at 4.5s excludes previously failed no-image link
    await act(async () => {
      jest.advanceTimersByTime(2500);
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(pollUrls.length).toBe(2);
    expect(pollUrls[1]).toContain('slow-16s');
    expect(pollUrls[1]).not.toContain('no-image');

    // Advance past 11s to the 5th poll at 16s to resolve slow image
    await act(async () => {
      jest.advanceTimersByTime(12000);
      await Promise.resolve();
      await Promise.resolve();
    });

    await waitFor(() => {
      expect(
        screen.getByRole('img', { name: 'Slow Publisher Story' })
      ).toHaveAttribute('src', 'https://cdn.example.com/slow-16s.jpg');
    });

    // Navigate to page 2 -> no further stale page-1 polling occurs
    const pollsBeforePage2 = pollUrls.length;
    fireEvent.click(screen.getByRole('button', { name: /next/i }));
    await screen.findByText('Page Two Story');
    await act(async () => {
      jest.advanceTimersByTime(5000);
      await Promise.resolve();
    });
    expect(pollUrls.length).toBe(pollsBeforePage2);

    jest.useRealTimers();
  });

  test('renders cross-publisher comparison cards and sections asynchronously, and handles failure retry', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-compare');

    let comparePostCount = 0;
    let pollCompareCount = 0;
    let failFirstCompare = true;

    jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 5,
          name: 'Dev',
          email: 'dev@example.com',
          has_google_api_key: true,
          google_api_key_hint: 'AIza...9999',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Parliament passes clean energy act - AP',
              link: 'https://ap.example.com/clean-energy',
              published: '2026-12-17T10:00:00Z',
              content: 'Parliament voted to pass the clean energy act.',
              img_url: 'https://cdn.example.com/ap.jpg',
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        return jsonResponse({
          article_id: 77,
          status: 'completed',
          summary: 'Parliament passed clean energy incentives.',
          is_political: true,
          bias_leaning: 'Center',
          bias_leaning_score: 0,
          bias_score: 18,
          bias_explanation: 'Balanced legislative coverage.',
          key_indicators: ['Vote tally'],
          analysis_source: 'full_article',
          cached: true,
        });
      }
      if (url === '/articles/compare' && options.method === 'POST') {
        comparePostCount += 1;
        if (comparePostCount === 1 && failFirstCompare) {
          failFirstCompare = false;
          return jsonResponse({ article_id: 77, status: 'pending' }, { status: 202 });
        }
        return jsonResponse({ article_id: 77, status: 'pending' }, { status: 202 });
      }
      if (url === '/articles/77/comparison') {
        pollCompareCount += 1;
        if (pollCompareCount === 1) {
          return jsonResponse({
            article_id: 77,
            status: 'failed',
            error_message: 'RSS discovery temporarily unavailable.',
          });
        }
        return jsonResponse({
          article_id: 77,
          status: 'completed',
          source_context_mode: 'mixed',
          compared_articles: [
            {
              title: 'Senate clears clean energy bill after debate - Reuters',
              link: 'https://reuters.example.com/clean-energy',
              source: 'Reuters',
              published: '2026-12-17T11:00:00Z',
              img_url: null,
              content_source: 'full_article',
              summary: 'Reuters covered the final senate vote tally and industry reaction.',
              observations: 'Emphasized grid investment provisions.',
            },
          ],
          common_facts: [
            {
              fact: 'The clean energy legislation passed both chambers.',
              cited_publishers: ['AP', 'Reuters'],
            },
          ],
          coverage_differences: [
            {
              publisher: 'Reuters',
              emphasis: 'Market impact',
              detail: 'Included utility company reactions.',
            },
          ],
          conflicting_claims: [
            {
              topic: 'Cost estimate',
              claims: [
                { publisher: 'AP', claim: 'Estimated $12B over 5 years.' },
                { publisher: 'Reuters', claim: 'Industry analysts cited $15B.' },
              ],
              resolution_note: 'Different baseline years used.',
            },
          ],
          headline_framing: {
            summary: 'Both outlets used matter-of-fact legislative headlines.',
            comparisons: [
              {
                publisher: 'Reuters',
                headline: 'Senate clears clean energy bill after debate',
                wording_and_tone: 'Neutral legislative tone.',
              },
            ],
          },
          missing_context: [
            {
              detail: 'Regional utility grid deadlines',
              reported_by: ['Reuters'],
              context_note: 'Omitted from AP summary.',
            },
          ],
          overall_comparison: 'Coverage aligns on the bill passage while varying on economic cost framing.',
          cached: false,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);
    const card = await screen.findByRole('button', {
      name: /Parliament passes clean energy act - AP/i,
    });
    fireEvent.click(card);

    // Individual analysis renders first; comparison must NOT auto-run or spend tokens before user clicks Compare Publishers
    await screen.findByText('Parliament passed clean energy incentives.');
    await screen.findByText('How Other Publishers Cover This Story');
    expect(comparePostCount).toBe(0);

    fireEvent.click(screen.getByRole('button', { name: /compare publishers/i }));

    await screen.findByText(
      /RSS discovery temporarily unavailable/i,
      {},
      { timeout: 3000 }
    );
    expect(comparePostCount).toBe(1);
    expect(screen.getByText('Parliament passed clean energy incentives.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /retry comparison/i }));

    await waitFor(() => {
      expect(
        screen.getByText('Senate clears clean energy bill after debate - Reuters')
      ).toBeInTheDocument();
    }, { timeout: 3000 });

    expect(screen.getByText(/Partial source depth/i)).toBeInTheDocument();
    expect(screen.getByText('Commonly Reported Facts')).toBeInTheDocument();
    expect(
      screen.getByText(/The clean energy legislation passed both chambers/i)
    ).toBeInTheDocument();
    expect(screen.getByText('Differences in Coverage')).toBeInTheDocument();
    expect(screen.getByText('Conflicting Claims')).toBeInTheDocument();
    expect(screen.getByText('Headline and Framing Analysis')).toBeInTheDocument();
    expect(screen.getByText('Missing Context')).toBeInTheDocument();
    expect(screen.getByText('Overall Comparison')).toBeInTheDocument();
    const readLink = screen.getByRole('link', { name: /read article/i });
    expect(readLink).toHaveAttribute('href', 'https://reuters.example.com/clean-energy');
  });

  test('renders AI Fact Check section with pending polling, all 4 statuses, evidence links, retry/re-check, and abort on article switch', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-factcheck');

    let factCheckPostCount = 0;
    let factCheckForceFlags = [];
    let pollAttempts = 0;
    let abortedSignals = 0;

    jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
      if (url === '/auth/me') {
        return jsonResponse({
          id: 9,
          name: 'Fact User',
          email: 'fc@example.com',
          has_google_api_key: true,
          google_api_key_hint: 'AIza...8888',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 2,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Central bank lowers rate by 25 bps - AP',
              link: 'https://ap.example.com/rate-cut',
              published: '2026-12-17T10:00:00Z',
              content: 'The central bank lowered its benchmark rate by 25 basis points to 6.25%.',
              img_url: null,
            },
            {
              id: null,
              title: 'Trade ministry publishes export data - Reuters',
              link: 'https://reuters.example.com/exports',
              published: '2026-12-17T11:00:00Z',
              content: 'Export figures grew in November.',
              img_url: null,
            },
          ],
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        const body = JSON.parse(options.body || '{}');
        if (body.link === 'https://reuters.example.com/exports') {
          return jsonResponse({
            article_id: 202,
            status: 'completed',
            summary: 'Trade exports increased in November.',
            is_political: false,
            bias_score: 12,
            bias_explanation: 'Standard economic reporting.',
            key_indicators: [],
            analysis_source: 'full_article',
            cached: true,
          });
        }
        return jsonResponse({
          article_id: 101,
          status: 'completed',
          summary: 'Central bank lowered rates by 25 bps.',
          is_political: false,
          bias_score: 10,
          bias_explanation: 'Straightforward financial reporting.',
          key_indicators: ['Central bank release'],
          analysis_source: 'full_article',
          cached: true,
        });
      }
      if (url === '/articles/fact-check' && options.method === 'POST') {
        const body = JSON.parse(options.body || '{}');
        factCheckPostCount += 1;
        factCheckForceFlags.push(Boolean(body.force));
        if (body.link === 'https://reuters.example.com/exports') {
          return new Promise((_resolve, reject) => {
            if (options.signal) {
              options.signal.addEventListener('abort', () => {
                abortedSignals += 1;
                const abortErr = new Error('Aborted');
                abortErr.name = 'AbortError';
                reject(abortErr);
              });
            }
          });
        }
        return jsonResponse({ article_id: 101, status: 'pending' }, { status: 202 });
      }
      if (url === '/articles/101/fact-check') {
        pollAttempts += 1;
        if (pollAttempts === 1) {
          return jsonResponse({
            article_id: 101,
            status: 'failed',
            error_message: 'Fact-check rate limit exceeded temporarily.',
          });
        }
        return jsonResponse({
          article_id: 101,
          status: 'completed',
          fact_check_version: 1,
          source_context_mode: 'rss_snippet',
          overall_summary: 'One claim is supported, one partially supported, one contradicted, and one lacks evidence.',
          coverage_note: 'Evaluated from available independent RSS snippets.',
          claims: [
            {
              claim_id: 'C1',
              claim_text: 'The central bank lowered its policy rate to 6.25%.',
              claim_type: 'numerical',
              importance: 'high',
              status: 'supported',
              explanation: 'Reuters confirmed the 25 bps cut to 6.25%.',
              supporting_evidence: [
                {
                  source_id: 'S1',
                  publisher: 'Reuters',
                  title: 'Central bank cuts policy rate to 6.25%',
                  url: 'https://reuters.example.com/rate-cut',
                  published: '2026-12-17T10:30:00Z',
                  passage: 'Policymakers lowered the benchmark rate to 6.25%.',
                  content_source: 'rss_snippet',
                },
              ],
              contradicting_evidence: [],
              source_links: ['https://reuters.example.com/rate-cut'],
              confidence: 'medium',
              limitations: 'Evidence came from RSS snippets only.',
            },
            {
              claim_id: 'C2',
              claim_text: 'All seven board members voted for the cut.',
              claim_type: 'policy_decision',
              importance: 'medium',
              status: 'partially_supported',
              explanation: 'The board approved the cut, though one member dissented.',
              supporting_evidence: [
                {
                  source_id: 'S2',
                  publisher: 'BBC',
                  title: 'Rate decision splits board',
                  url: 'https://bbc.example.com/rate-vote',
                  published: '2026-12-17T11:00:00Z',
                  passage: 'Six board members backed the cut while one voted to hold.',
                  content_source: 'full_article',
                },
              ],
              contradicting_evidence: [],
              source_links: ['https://bbc.example.com/rate-vote'],
              confidence: 'medium',
              limitations: '',
            },
            {
              claim_id: 'C3',
              claim_text: 'The bank simultaneously doubled commercial reserve requirements.',
              claim_type: 'policy_decision',
              importance: 'high',
              status: 'contradicted',
              explanation: 'Official policy release states reserve requirements remained unchanged.',
              supporting_evidence: [],
              contradicting_evidence: [
                {
                  source_id: 'S3',
                  publisher: 'Financial Times',
                  title: 'Reserve ratios held steady after cut',
                  url: 'https://ft.example.com/reserves',
                  published: '2026-12-17T11:15:00Z',
                  passage: 'The bank kept commercial reserve ratios unchanged.',
                  content_source: 'full_article',
                },
              ],
              source_links: ['https://ft.example.com/reserves'],
              confidence: 'high',
              limitations: '',
            },
            {
              claim_id: 'C4',
              claim_text: 'Retail mortgage demand tripled the same afternoon.',
              claim_type: 'numerical',
              importance: 'low',
              status: 'insufficient_evidence',
              explanation: 'No retrieved independent reporting verifies same-day mortgage volume.',
              supporting_evidence: [],
              contradicting_evidence: [],
              source_links: [],
              confidence: 'low',
              limitations: 'No matching primary data found.',
            },
          ],
          cached: false,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);
    const firstCard = await screen.findByRole('button', {
      name: /Central bank lowers rate by 25 bps - AP/i,
    });
    fireEvent.click(firstCard);

    await screen.findByText('Central bank lowered rates by 25 bps.');
    await screen.findByText('AI Fact Check');
    expect(factCheckPostCount).toBe(0);

    fireEvent.click(screen.getByRole('button', { name: /fact-check claims/i }));

    // Pending poll #1 returns failed; individual summary stays intact
    await screen.findByText(/Fact-check rate limit exceeded temporarily/i, {}, { timeout: 3000 });
    expect(screen.getByText('Central bank lowered rates by 25 bps.')).toBeInTheDocument();

    // Retry succeeds with all 4 statuses & evidence links
    fireEvent.click(screen.getByRole('button', { name: /retry fact check/i }));

    await screen.findByText(
      /The central bank lowered its policy rate to 6.25%/i,
      {},
      { timeout: 3000 }
    );
    expect(screen.getByText('Supported')).toBeInTheDocument();
    expect(screen.getByText('Partially Supported')).toBeInTheDocument();
    expect(screen.getByText('Contradicted')).toBeInTheDocument();
    expect(screen.getByText('Insufficient Evidence')).toBeInTheDocument();
    expect(screen.getByText(/Limited source material: evidence checks relied on RSS snippets/i)).toBeInTheDocument();
    expect(screen.getAllByText('Medium confidence').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('High confidence')).toBeInTheDocument();
    expect(screen.getByText('Low confidence')).toBeInTheDocument();
    expect(screen.getByText(/Policymakers lowered the benchmark rate to 6.25%/i)).toBeInTheDocument();
    expect(screen.getByText(/The bank kept commercial reserve ratios unchanged/i)).toBeInTheDocument();

    const sourceLinks = screen.getAllByRole('link', { name: /view source/i });
    expect(sourceLinks[0]).toHaveAttribute('href', 'https://reuters.example.com/rate-cut');
    expect(sourceLinks[2]).toHaveAttribute('href', 'https://ft.example.com/reserves');

    // Re-check triggers forced regeneration
    fireEvent.click(screen.getByRole('button', { name: /re-check/i }));
    await waitFor(() => {
      expect(factCheckForceFlags[factCheckForceFlags.length - 1]).toBe(true);
    }, { timeout: 3000 });

    // Switching to another article while a fact-check is in flight aborts the pending request
    const secondCard = screen.getByRole('button', {
      name: /Trade ministry publishes export data - Reuters/i,
    });
    fireEvent.click(secondCard);
    await screen.findByText('Trade exports increased in November.');
    fireEvent.click(screen.getByRole('button', { name: /fact-check claims/i }));
    fireEvent.click(screen.getByRole('button', { name: /close analysis panel/i }));

    await waitFor(() => {
      expect(abortedSignals).toBeGreaterThanOrEqual(1);
    });
  });

  test('renders Daily Briefing UI, handles empty/error/generate/regenerate/duration switch, Web Speech playback, cleanup, and article navigation', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-briefing');

    const originalSpeechSynthesis = window.speechSynthesis;
    const originalUtterance = window.SpeechSynthesisUtterance;
    const spokenUtterances = [];
    const synthMock = {
      speak: jest.fn((utterance) => {
        spokenUtterances.push(utterance);
      }),
      pause: jest.fn(),
      resume: jest.fn(),
      cancel: jest.fn(),
      getVoices: jest.fn(() => [
        { name: 'English (espeak)', lang: 'en-US', localService: true, voiceURI: 'espeak-en' },
        { name: 'Google US English', lang: 'en-US', localService: false, voiceURI: 'Google US English' },
        { name: 'Google UK English Female', lang: 'en-GB', localService: false, voiceURI: 'Google UK English Female' },
      ]),
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
    };

    class MockUtterance {
      constructor(text) {
        this.text = text;
        this.lang = '';
        this.rate = 1;
        this.voice = null;
        this.onend = null;
        this.onerror = null;
      }
    }

    Object.defineProperty(window, 'speechSynthesis', {
      configurable: true,
      writable: true,
      value: synthMock,
    });
    Object.defineProperty(window, 'SpeechSynthesisUtterance', {
      configurable: true,
      writable: true,
      value: MockUtterance,
    });

    const generateBodies = [];
    let pollCalls = 0;

    try {
      jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
        if (url === '/auth/me') {
          return jsonResponse({
            id: 11,
            name: 'Listener',
            email: 'listener@example.com',
            has_google_api_key: true,
            google_api_key_hint: 'AIza...7777',
          });
        }
        if (url === '/homepage?skip=0&limit=15') {
          return jsonResponse({
            query: 'Top Stories',
            new_articles_saved: 0,
            total_articles: 1,
            skip: 0,
            limit: 15,
            articles: [
              {
                id: null,
                title: 'Grid treaty signed in Brussels - AP',
                link: 'https://ap.example.com/grid-treaty',
                published: '2026-12-17T08:00:00Z',
                content: 'Energy ministers finalized the cross-border power grid agreement.',
                img_url: null,
              },
            ],
          });
        }
        if (url === '/briefings/latest?duration_type=standard') {
          return jsonResponse({ detail: 'No audio briefing available.' }, { status: 404 });
        }
        if (url === '/briefings/latest?duration_type=quick') {
          return jsonResponse({
            id: 302,
            briefing_date: '2026-12-17',
            duration_type: 'quick',
            status: 'completed',
            briefing_version: 1,
            estimated_duration_seconds: 120,
            story_count: 1,
            source_context_mode: 'rss_snippet',
            intro: 'Good morning! Here is your quick briefing.',
            closing: 'Thank you for listening.',
            script: 'Good morning! Here is your quick briefing.\n\nQuick update on grid treaty.\n\nThank you for listening.',
            segments: [
              {
                story_index: 1,
                headline: 'Grid treaty signed in Brussels - AP',
                topic: 'Energy',
                spoken_text: 'First, energy ministers signed the Brussels grid treaty.',
                story_summary: 'Ministers finalized cross-border grid rules.',
              },
            ],
            articles: [
              {
                story_index: 1,
                title: 'Grid treaty signed in Brussels - AP',
                link: 'https://ap.example.com/grid-treaty',
                source: 'AP',
                published: '2026-12-17T08:00:00Z',
                summary: 'Ministers finalized cross-border grid rules.',
                topic: 'Energy',
                content_source: 'rss_snippet',
              },
            ],
            cached: true,
          });
        }
        if (url === '/briefings/generate' && options.method === 'POST') {
          const parsedBody = JSON.parse(options.body || '{}');
          generateBodies.push(parsedBody);
          return jsonResponse({ id: 301, briefing_date: '2026-12-17', duration_type: parsedBody.duration_type, status: 'pending' }, { status: 202 });
        }
        if (url === '/briefings/301') {
          pollCalls += 1;
          if (pollCalls === 1) {
            return jsonResponse({
              id: 301,
              briefing_date: '2026-12-17',
              duration_type: 'standard',
              status: 'failed',
              error_message: 'Temporary Gemini timeout during briefing script generation.',
            });
          }
          return jsonResponse({
            id: 301,
            briefing_date: '2026-12-17',
            duration_type: 'standard',
            status: 'completed',
            briefing_version: 1,
            estimated_duration_seconds: 290,
            story_count: 2,
            source_context_mode: 'mixed',
            intro: 'Good morning! Here are today’s top stories from News Unbiased.',
            closing: 'That wraps up your daily briefing.',
            script: 'Good morning! Here are today’s top stories.\n\nFirst, India manufacturing rose.\n\nThank you.',
            segments: [
              {
                story_index: 1,
                headline: 'India manufacturing expands 7.4% in Q3 - Reuters',
                topic: 'Economy',
                spoken_text: 'First, India manufacturing output expanded 7.4 percent in the third quarter.',
                story_summary: 'Manufacturing growth lifted third-quarter output to 7.4%.',
              },
              {
                story_index: 2,
                headline: 'EU approves clean power grid link - BBC',
                topic: 'Climate',
                spoken_text: 'Turning to Europe, lawmakers approved a clean electricity interconnect plan.',
                story_summary: 'New interconnect rules link regional offshore wind networks.',
              },
            ],
            articles: [
              {
                story_index: 1,
                title: 'India manufacturing expands 7.4% in Q3 - Reuters',
                link: 'https://reuters.example.com/india-mfg',
                source: 'Reuters',
                published: '2026-12-17T09:00:00Z',
                summary: 'Manufacturing growth lifted third-quarter output to 7.4%.',
                topic: 'Economy',
                content_source: 'full_article',
              },
              {
                story_index: 2,
                title: 'EU approves clean power grid link - BBC',
                link: 'https://bbc.example.com/eu-grid',
                source: 'BBC',
                published: '2026-12-17T10:00:00Z',
                summary: 'New interconnect rules link regional offshore wind networks.',
                topic: 'Climate',
                content_source: 'rss_snippet',
              },
            ],
            cached: false,
          });
        }
        if (url === '/articles/analyze' && options.method === 'POST') {
          return jsonResponse({
            article_id: 505,
            status: 'completed',
            summary: 'Manufacturing output rose 7.4% in the third quarter.',
            is_political: false,
            bias_score: 14,
            bias_explanation: 'Data-driven economic report.',
            key_indicators: ['GDP release'],
            analysis_source: 'full_article',
            cached: true,
          });
        }
        return jsonResponse({ images: {}, images_by_link: {} });
      });

      render(<App />);
      await screen.findByText('Grid treaty signed in Brussels - AP');

      // Open Daily Briefing from User menu options -> 404 latest renders helpful empty state
      expect(screen.queryByRole('button', { name: /daily briefing/i })).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
      fireEvent.click(screen.getByRole('button', { name: /daily briefing/i }));
      await screen.findByText('Your Daily News Briefing');
      await screen.findByText(/No standard audio briefing is loaded yet/i);

      // Generate -> first poll returns failed state cleanly
      fireEvent.click(screen.getByRole('button', { name: /generate briefing/i }));
      await screen.findByText(/Temporary Gemini timeout during briefing script generation/i, {}, { timeout: 3000 });

      // Retry succeeds with completed briefing + stories
      fireEvent.click(screen.getByRole('button', { name: /^retry$/i }));
      await screen.findByText('India manufacturing expands 7.4% in Q3 - Reuters', {}, { timeout: 3000 });
      expect(screen.getByText(/2 stories included/i)).toBeInTheDocument();
      expect(screen.getByText(/Date: 2026-12-17/i)).toBeInTheDocument();

      // Test Web Speech audio controls: Play -> Pause -> Resume -> 2nd most popular voice -> Speed -> Restart
      fireEvent.click(screen.getByRole('button', { name: /play briefing/i }));
      expect(synthMock.speak).toHaveBeenCalled();
      expect(spokenUtterances[0].voice.name).toBe('Google UK English Female');
      expect(spokenUtterances[0].lang).toBe('en-GB');
      expect(screen.getByRole('combobox', { name: /briefing voice model/i })).toHaveValue(
        'Google UK English Female'
      );
      expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /^pause$/i }));
      expect(synthMock.pause).toHaveBeenCalled();
      expect(screen.getByRole('button', { name: /^resume$/i })).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: /^resume$/i }));
      expect(synthMock.resume).toHaveBeenCalled();

      fireEvent.click(screen.getByRole('button', { name: '1.25x' }));
      expect(spokenUtterances[spokenUtterances.length - 1].rate).toBe(1.25);

      fireEvent.click(screen.getByRole('button', { name: /^restart$/i }));
      expect(synthMock.cancel).toHaveBeenCalled();

      // Clicking an article mentioned in the briefing skips audio playback & timestamp directly to that story
      const storyJumpButton = screen.getByRole('button', {
        name: /Skip audio briefing to Story 2: EU approves clean power grid link - BBC/i,
      });
      fireEvent.click(storyJumpButton);
      expect(
        spokenUtterances[spokenUtterances.length - 1].text
      ).toMatch(/Turning to Europe, lawmakers approved a clean electricity interconnect plan/i);
      const timelineSlider = screen.getByRole('slider', { name: /audio briefing timeline/i });
      expect(Number(timelineSlider.getAttribute('aria-valuenow'))).toBeGreaterThan(0);

      // Clicking on the audio timeline skips directly to the matching timestamp position
      jest.spyOn(timelineSlider, 'getBoundingClientRect').mockReturnValue({
        left: 0,
        top: 0,
        width: 200,
        height: 10,
        right: 200,
        bottom: 10,
      });
      fireEvent.click(timelineSlider, { clientX: 100 }); // 50%
      expect(Number(timelineSlider.getAttribute('aria-valuenow'))).toBeGreaterThanOrEqual(20);
      fireEvent.click(timelineSlider, { clientX: 199 }); // End / closing segment
      expect(
        spokenUtterances[spokenUtterances.length - 1].text
      ).toMatch(/That wraps up your daily briefing/i);

      // Jump back cleanly to Story 1 and inspect AI analysis without stopping playback
      fireEvent.click(
        screen.getByRole('button', {
          name: /Skip audio briefing to Story 1: India manufacturing expands 7\.4% in Q3 - Reuters/i,
        })
      );

      // Navigate to an article from the briefing without stopping audio playback
      const inspectButtons = screen.getAllByRole('button', { name: /inspect ai analysis/i });
      fireEvent.click(inspectButtons[0]);
      await screen.findByText('Manufacturing output rose 7.4% in the third quarter.');
      expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument();

      // Focusing a non-input part of the page and pressing Space pauses/resumes active audio briefing
      const summaryParagraph = screen.getByText('Manufacturing output rose 7.4% in the third quarter.');
      fireEvent.keyDown(summaryParagraph, { key: ' ', code: 'Space' });
      expect(synthMock.pause).toHaveBeenCalled();
      expect(screen.getByRole('button', { name: /^resume$/i })).toBeInTheDocument();

      fireEvent.keyDown(summaryParagraph, { key: ' ', code: 'Space' });
      expect(synthMock.resume).toHaveBeenCalled();
      expect(screen.getByRole('button', { name: /^pause$/i })).toBeInTheDocument();

      // Pressing Space inside search input must NOT pause/play the briefing
      const pauseCountBeforeSearch = synthMock.pause.mock.calls.length;
      const searchInput = screen.getByRole('searchbox', { name: /search news topics/i });
      fireEvent.keyDown(searchInput, { key: ' ', code: 'Space' });
      expect(synthMock.pause.mock.calls.length).toBe(pauseCountBeforeSearch);

      // Safe original link renders cleanly
      const originalLinks = screen.getAllByRole('link', { name: /read original/i });
      expect(originalLinks[0]).toHaveAttribute('href', 'https://reuters.example.com/india-mfg');

      // Regenerate sends force: true
      fireEvent.click(screen.getByRole('button', { name: /regenerate briefing/i }));
      await waitFor(() => {
        expect(generateBodies.some((b) => b.force === true && b.duration_type === 'standard')).toBe(true);
      }, { timeout: 3000 });
      await screen.findByRole('button', { name: /play briefing/i }, { timeout: 3000 });

      // Switching duration loads Quick briefing and stops active playback cleanly
      const cancelsBeforeSwitch = synthMock.cancel.mock.calls.length;
      fireEvent.click(screen.getByRole('button', { name: /quick/i }));
      expect(synthMock.cancel.mock.calls.length).toBeGreaterThan(cancelsBeforeSwitch);
      await screen.findByText(/Ministers finalized cross-border grid rules/i);

      // Closing Daily Briefing stops audio playback and hides section
      const cancelsBeforeClose = synthMock.cancel.mock.calls.length;
      fireEvent.click(screen.getByRole('button', { name: /close daily briefing/i }));
      expect(synthMock.cancel.mock.calls.length).toBeGreaterThan(cancelsBeforeClose);
      expect(screen.queryByText('Your Daily News Briefing')).not.toBeInTheDocument();

      // Pressing Space when Daily Briefing is closed/inactive must not start playback
      const speakCallsAfterClose = synthMock.speak.mock.calls.length;
      fireEvent.keyDown(document.body, { key: ' ', code: 'Space' });
      expect(synthMock.speak.mock.calls.length).toBe(speakCallsAfterClose);
    } finally {
      Object.defineProperty(window, 'speechSynthesis', {
        configurable: true,
        writable: true,
        value: originalSpeechSynthesis,
      });
      Object.defineProperty(window, 'SpeechSynthesisUtterance', {
        configurable: true,
        writable: true,
        value: originalUtterance,
      });
    }
  }, 10000);

  test('renders category navigation bar, fetches category feeds, resets pagination, reuses cache, aborts rapid switches, and preserves analysis', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-cat-user');

    const requestedUrls = [];
    const abortedUrls = [];

    jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
      requestedUrls.push(url);
      if (url === '/auth/me') {
        return jsonResponse({
          id: 21,
          name: 'Cat User',
          email: 'cat@example.com',
          has_google_api_key: true,
          google_api_key_hint: 'AIza...4321',
        });
      }
      if (url === '/homepage?skip=0&limit=15') {
        return jsonResponse({
          query: 'Top Stories',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Latest Homepage Headline - AP',
              link: 'https://ap.example.com/latest',
              published: '2026-12-17T10:00:00Z',
              content: 'Top stories lead.',
              img_url: null,
            },
          ],
        });
      }
      if (url === '/categories') {
        return jsonResponse({
          default_category: 'latest',
          categories: [
            { id: 'politics', name: 'Politics', description: 'Politics' },
            { id: 'technology', name: 'Technology', description: 'Tech' },
            { id: 'business', name: 'Business', description: 'Business' },
            { id: 'science', name: 'Science', description: 'Science' },
            { id: 'world', name: 'World News', description: 'World' },
            { id: 'india', name: 'India', description: 'India' },
            { id: 'sports', name: 'Sports', description: 'Sports' },
            { id: 'entertainment', name: 'Entertainment', description: 'Entertainment' },
            { id: 'health', name: 'Health', description: 'Health' },
            { id: 'environment', name: 'Environment', description: 'Environment' },
            { id: 'education', name: 'Education', description: 'Education' },
            { id: 'lifestyle', name: 'Lifestyle', description: 'Lifestyle' },
          ],
        });
      }
      if (url === '/categories/technology/articles?skip=0&limit=15&sort=newest') {
        return jsonResponse({
          query: 'Technology',
          category: 'technology',
          sort: 'newest',
          new_articles_saved: 0,
          total_articles: 16,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'AI Chip Architecture Unveiled - Reuters',
              link: 'https://reuters.example.com/ai-chip',
              published: '2026-12-17T12:00:00Z',
              content: 'Engineers announced a new AI processor.',
              img_url: null,
            },
          ],
          cached: false,
          stale: false,
        });
      }
      if (url === '/categories/technology/articles?skip=15&limit=15&sort=newest') {
        return jsonResponse({
          query: 'Technology',
          category: 'technology',
          sort: 'newest',
          new_articles_saved: 0,
          total_articles: 16,
          skip: 15,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Open Source Kernel Release - LWN',
              link: 'https://lwn.example.com/kernel',
              published: '2026-12-17T09:00:00Z',
              content: 'Kernel maintainers published LTS update.',
              img_url: null,
            },
          ],
          cached: false,
          stale: false,
        });
      }
      if (url === '/categories/science/articles?skip=0&limit=15&sort=newest') {
        return jsonResponse({
          query: 'Science',
          category: 'science',
          sort: 'newest',
          new_articles_saved: 0,
          total_articles: 0,
          skip: 0,
          limit: 15,
          articles: [],
          cached: false,
          stale: false,
        });
      }
      if (url === '/categories/health/articles?skip=0&limit=15&sort=newest') {
        return new Promise((_resolve, reject) => {
          if (options.signal) {
            options.signal.addEventListener('abort', () => {
              abortedUrls.push(url);
              const abortErr = new Error('Aborted');
              abortErr.name = 'AbortError';
              reject(abortErr);
            });
          }
        });
      }
      if (url === '/categories/sports/articles?skip=0&limit=15&sort=newest') {
        return jsonResponse({
          query: 'Sports',
          category: 'sports',
          sort: 'newest',
          new_articles_saved: 0,
          total_articles: 1,
          skip: 0,
          limit: 15,
          articles: [
            {
              id: null,
              title: 'Championship Final Goes to Overtime - ESPN',
              link: 'https://espn.example.com/final-overtime',
              published: '2026-12-17T14:00:00Z',
              content: 'thrilling final match highlight.',
              img_url: null,
            },
          ],
          cached: false,
          stale: false,
        });
      }
      if (url === '/articles/analyze' && options.method === 'POST') {
        return jsonResponse({
          article_id: 901,
          status: 'completed',
          summary: 'Summary of the championship final match.',
          is_political: false,
          bias_score: 8,
          bias_explanation: 'Neutral sports match recap.',
          key_indicators: [],
          analysis_source: 'full_article',
          cached: true,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    render(<App />);
    await screen.findByText('Latest Homepage Headline - AP');

    // Category bar renders Latest + all 12 categories cleanly with Latest highlighted by default
    const categoryNav = screen.getByRole('navigation', { name: /news categories/i });
    const latestBtn = screen.getByRole('button', { name: 'Latest' });
    expect(latestBtn).toHaveClass('is-active');
    expect(latestBtn).toHaveAttribute('aria-pressed', 'true');
    for (const label of [
      'Politics',
      'Technology',
      'Business',
      'Science',
      'World News',
      'India',
      'Sports',
      'Entertainment',
      'Health',
      'Environment',
      'Education',
      'Lifestyle',
    ]) {
      expect(categoryNav).toHaveTextContent(label);
    }

    // Select Technology -> updates feed, active highlight, and supports pagination
    const techBtn = screen.getByRole('button', { name: 'Technology' });
    fireEvent.click(techBtn);
    await screen.findByText('AI Chip Architecture Unveiled - Reuters');
    expect(techBtn).toHaveClass('is-active');
    expect(latestBtn).not.toHaveClass('is-active');
    expect(screen.getByRole('heading', { name: 'Technology' })).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /^next$/i }));
    await screen.findByText('Open Source Kernel Release - LWN');

    // Switching to Science resets pagination to skip=0 and displays empty state cleanly
    const scienceBtn = screen.getByRole('button', { name: 'Science' });
    fireEvent.click(scienceBtn);
    await screen.findByText(/No articles are currently available in "Science"/i);
    expect(requestedUrls).toContain('/categories/science/articles?skip=0&limit=15&sort=newest');

    // Switching back to Technology page 0 reuses frontend client cache without redundant fetch!
    const techCallsBefore = requestedUrls.filter(
      (u) => u === '/categories/technology/articles?skip=0&limit=15&sort=newest'
    ).length;
    fireEvent.click(techBtn);
    await screen.findByText('AI Chip Architecture Unveiled - Reuters');
    const techCallsAfter = requestedUrls.filter(
      (u) => u === '/categories/technology/articles?skip=0&limit=15&sort=newest'
    ).length;
    expect(techCallsAfter).toBe(techCallsBefore);

    // Rapid category switch (Health slow request -> Sports) aborts Health request cleanly
    fireEvent.click(screen.getByRole('button', { name: 'Health' }));
    const sportsBtn = screen.getByRole('button', { name: 'Sports' });
    fireEvent.click(sportsBtn);
    await screen.findByText('Championship Final Goes to Overtime - ESPN');
    expect(abortedUrls).toContain('/categories/health/articles?skip=0&limit=15&sort=newest');
    expect(sportsBtn).toHaveClass('is-active');

    // Opening and closing AI analysis panel preserves active category selection & feed
    fireEvent.click(
      screen.getByRole('button', { name: /Championship Final Goes to Overtime - ESPN/i })
    );
    await screen.findByText('Summary of the championship final match.');
    expect(sportsBtn).toHaveClass('is-active');
    fireEvent.click(screen.getByRole('button', { name: /close analysis panel/i }));
    expect(sportsBtn).toHaveClass('is-active');
    expect(screen.getByText('Championship Final Goes to Overtime - ESPN')).toBeInTheDocument();
  });

  test('supports direct Continue with Google in account menu and login/signup modal', async () => {
    const originalGoogle = window.google;
    const googleAuthCalls = [];

    window.google = {
      accounts: {
        oauth2: {
          initTokenClient: jest.fn(({ client_id, callback }) => ({
            requestAccessToken: jest.fn(() => {
              expect(client_id).toBe('test-google-client-id.apps.googleusercontent.com');
              callback({ access_token: 'google-oauth-access-token-123' });
            }),
          })),
        },
      },
    };

    try {
      jest.spyOn(global, 'fetch').mockImplementation(async (url, options = {}) => {
        if (url === '/homepage?skip=0&limit=15') {
          return jsonResponse(emptyHomepagePayload());
        }
        if (url === '/auth/config') {
          return jsonResponse({
            google_client_id: 'test-google-client-id.apps.googleusercontent.com',
            google_login_enabled: true,
          });
        }
        if (url === '/auth/google' && options.method === 'POST') {
          const parsedBody = JSON.parse(options.body || '{}');
          googleAuthCalls.push(parsedBody);
          return jsonResponse({
            access_token: 'app-jwt-from-google',
            token_type: 'bearer',
            user: {
              id: 88,
              name: 'Neha Verma',
              email: 'neha@gmail.com',
              has_google_api_key: false,
              google_api_key_hint: null,
            },
          });
        }
        return jsonResponse({ images: {}, images_by_link: {} });
      });

      render(<App />);

      // Wait for /auth/config discovery cleanly
      await waitFor(() => {
        expect(global.fetch).toHaveBeenCalledWith(
          '/auth/config',
          expect.objectContaining({ method: 'GET' })
        );
      });

      // Open account menu -> direct Continue with Google button is immediately visible
      fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
      expect(screen.getByRole('button', { name: /continue with google/i })).toBeInTheDocument();

      // Open Create account tab -> Continue with Google also available inside modal
      fireEvent.click(screen.getByRole('button', { name: 'Create account' }));
      const modalGoogleBtn = screen.getByRole('button', { name: /continue with google/i });
      fireEvent.click(modalGoogleBtn);

      await waitFor(() => {
        expect(window.localStorage.getItem('news_unbiased_token')).toBe('app-jwt-from-google');
      });
      expect(googleAuthCalls).toEqual([
        { credential: null, access_token: 'google-oauth-access-token-123' },
      ]);
      expect(screen.getByRole('button', { name: 'Account menu' })).toHaveClass('is-signed-in');

      // Log out -> verify unconfigured client ID displays helpful guidance cleanly
      fireEvent.click(screen.getByRole('button', { name: 'Account menu' }));
      expect(screen.getByText('Neha Verma')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Log out' }));
    } finally {
      window.google = originalGoogle;
    }
  });

  test('neutralizes javascript URLs and XSS payloads in articles, AI output, and source links', async () => {
    window.localStorage.setItem('news_unbiased_token', 'jwt-xss-test');

    jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
      if (url.includes('/auth/me')) {
        return jsonResponse({
          id: 5,
          name: 'Sec Tester',
          email: 'sec@example.com',
          has_google_api_key: true,
          google_api_key_hint: '••••9999',
        });
      }
      if (url.includes('/auth/config')) {
        return jsonResponse({ google_client_id: null, google_login_enabled: false });
      }
      if (url.includes('/categories/latest/articles') || url.includes('/homepage')) {
        return jsonResponse({
          query: 'Top Stories',
          total_articles: 2,
          articles: [
            {
              id: null,
              title: '<img src=x onerror=alert(1)> Breaking Policy Update',
              link: 'javascript:alert(1)',
              published: '2026-12-17T08:00:00Z',
              content: '<script>window.__xss=1</script>Safe summary text',
              img_url: 'javascript:alert(2)',
              source: 'Untrusted Feed',
            },
            {
              id: null,
              title: 'Valid Link Article',
              link: 'https://news.example.com/safe-story',
              published: '2026-12-17T07:00:00Z',
              content: 'Safe snippet',
              img_url: 'https://cdn.example.com/pic.jpg',
              source: 'Example News',
            },
          ],
        });
      }
      if (url.includes('/articles/analyze')) {
        return jsonResponse({
          article_id: 901,
          status: 'completed',
          summary: '<script>alert("xss")</script>Neutral factual summary.',
          is_political: false,
          bias_leaning: null,
          bias_leaning_score: null,
          bias_score: 12,
          bias_explanation: 'Minimal bias <img src=x onerror=alert(3)>.',
          key_indicators: ['<b>Quoted fact</b>'],
          analysis_source: 'rss_snippet',
          cached: true,
        });
      }
      return jsonResponse({ images: {}, images_by_link: {} });
    });

    const { container } = render(<App />);

    // Both rendered via React text nodes without injecting raw script/img XSS elements
    await screen.findByText('<img src=x onerror=alert(1)> Breaking Policy Update');
    expect(container.querySelector('script')).toBeNull();
    expect(window.__xss).toBeUndefined();

    // Unsafe javascript: image URL is never used as an <img src>
    const imgs = Array.from(container.querySelectorAll('img'));
    expect(imgs.some((el) => (el.getAttribute('src') || '').startsWith('javascript:'))).toBe(false);

    // Click unsafe-link card to open analysis panel -> Visit article link must NOT be rendered for javascript: URL
    fireEvent.click(screen.getByText('<img src=x onerror=alert(1)> Breaking Policy Update'));
    await screen.findByText('<script>alert("xss")</script>Neutral factual summary.');
    expect(screen.queryByRole('link', { name: 'Visit article' })).not.toBeInTheDocument();

    // Click safe-link card -> Visit article uses rel="noopener noreferrer"
    fireEvent.click(screen.getByText('Valid Link Article'));
    const visitLink = await screen.findByRole('link', { name: 'Visit article' });
    expect(visitLink).toHaveAttribute('href', 'https://news.example.com/safe-story');
    expect(visitLink).toHaveAttribute('rel', 'noopener noreferrer');
  });

  test('opens article analysis as a dedicated full page on mobile viewports with Back to Home and browser popstate', async () => {
    const originalMatchMedia = window.matchMedia;
    const originalScrollTo = window.scrollTo;
    const pushStateSpy = jest.spyOn(window.history, 'pushState');
    const backSpy = jest.spyOn(window.history, 'back').mockImplementation(() => {});
    const scrollCalls = [];

    window.matchMedia = jest.fn().mockImplementation((query) => ({
      matches: query === '(max-width: 768px)',
      media: query,
      addEventListener: jest.fn(),
      removeEventListener: jest.fn(),
      addListener: jest.fn(),
      removeListener: jest.fn(),
    }));
    window.scrollTo = jest.fn((x, y) => scrollCalls.push([x, y]));
    Object.defineProperty(window, 'scrollY', { value: 340, configurable: true, writable: true });

    window.localStorage.setItem('news_unbiased_token', 'jwt-mobile-user');

    try {
      jest.spyOn(global, 'fetch').mockImplementation(async (url) => {
        if (url.includes('/auth/me')) {
          return jsonResponse({
            id: 11,
            name: 'Mobile Reader',
            email: 'mobile@example.com',
            has_google_api_key: true,
            google_api_key_hint: '••••1234',
          });
        }
        if (url.includes('/auth/config')) {
          return jsonResponse({ google_client_id: null, google_login_enabled: false });
        }
        if (url.includes('/homepage')) {
          return jsonResponse({
            query: 'Top Stories',
            total_articles: 2,
            skip: 0,
            limit: 15,
            articles: [
              {
                id: null,
                title: 'Mobile Lead Headline - Reuters',
                link: 'https://news.example.com/mobile-lead',
                published: '2026-12-20T10:00:00Z',
                content: 'Lead story snippet',
                img_url: 'https://cdn.example.com/lead.jpg',
                source: 'Reuters',
              },
              {
                id: null,
                title: 'Second Feed Story - BBC',
                link: 'https://news.example.com/second-story',
                published: '2026-12-20T09:00:00Z',
                content: 'Second story snippet',
                img_url: null,
                source: 'BBC',
              },
            ],
          });
        }
        if (url.includes('/articles/analyze')) {
          return jsonResponse({
            article_id: 501,
            status: 'completed',
            summary: 'Focused mobile AI analysis summary.',
            is_political: false,
            bias_leaning: null,
            bias_leaning_score: null,
            bias_score: 18,
            bias_explanation: 'Balanced reporting across primary quotes.',
            key_indicators: ['Direct official quote'],
            analysis_source: 'full_article',
            cached: true,
          });
        }
        return jsonResponse({ images: {}, images_by_link: {} });
      });

      const { container } = render(<App />);

      const firstCard = await screen.findByText('Mobile Lead Headline - Reuters');
      expect(screen.getByText('Second Feed Story - BBC')).toBeInTheDocument();
      expect(screen.getByRole('search')).toBeInTheDocument();

      // Open article on mobile -> switches to dedicated page, hiding homepage grid/search/pagination
      fireEvent.click(firstCard);

      await screen.findByText('Focused mobile AI analysis summary.');
      expect(screen.queryByText('Second Feed Story - BBC')).not.toBeInTheDocument();
      expect(screen.queryByRole('search')).not.toBeInTheDocument();
      expect(container.querySelector('.analysis-pane')).toHaveClass('is-mobile-page');
      expect(pushStateSpy).toHaveBeenCalled();
      expect(scrollCalls).toContainEqual([0, 0]);

      // Tap header "Back to home" button -> returns to homepage feed & restores scroll position
      fireEvent.click(screen.getByRole('button', { name: 'Back to home' }));

      await screen.findByText('Second Feed Story - BBC');
      expect(screen.getByRole('search')).toBeInTheDocument();
      expect(container.querySelector('.analysis-pane')).toBeNull();
      expect(backSpy).toHaveBeenCalled();
      expect(scrollCalls[scrollCalls.length - 1]).toEqual([0, 340]);

      // Open again, then trigger native browser Back (popstate)
      fireEvent.click(screen.getByText('Mobile Lead Headline - Reuters'));
      await screen.findByText('Focused mobile AI analysis summary.');
      expect(screen.queryByText('Second Feed Story - BBC')).not.toBeInTheDocument();

      window.dispatchEvent(new PopStateEvent('popstate'));
      await screen.findByText('Second Feed Story - BBC');
      expect(container.querySelector('.analysis-pane')).toBeNull();
    } finally {
      window.matchMedia = originalMatchMedia;
      window.scrollTo = originalScrollTo;
      pushStateSpy.mockRestore();
      backSpy.mockRestore();
    }
  });

  test('supports switching viewing modes with localStorage persistence and zero extra fetches', async () => {
    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation((url) => {
      if (String(url).includes('/homepage')) {
        return Promise.resolve(
          jsonResponse({
            query: 'Top Stories',
            total_articles: 2,
            skip: 0,
            limit: 15,
            articles: [
              {
                id: null,
                title: 'Global Climate Summit Opens',
                link: 'https://www.theguardian.com/climate-1',
                published: '2026-12-20T10:00:00Z',
                source: 'The Guardian',
                img_url: 'https://i.guim.co.uk/climate.jpg',
              },
              {
                id: null,
                title: 'AI Chip Demand Surges',
                link: 'https://techcrunch.com/chip-1',
                published: '2026-12-20T09:00:00Z',
                source: 'TechCrunch',
                img_url: null,
              },
            ],
            available_publishers: ['TechCrunch', 'The Guardian'],
            available_countries: ['UK', 'US'],
          })
        );
      }
      if (String(url).includes('/categories')) {
        return Promise.resolve(jsonResponse({ default_category: 'latest', categories: [] }));
      }
      return Promise.resolve(jsonResponse({ images: {}, images_by_link: {}, pending_links: [], failed_links: [] }));
    });

    const { container } = render(<App />);
    await screen.findByText('Global Climate Summit Opens');
    const callsBeforeToggle = fetchSpy.mock.calls.length;

    expect(container.querySelector('.article-grid')).toHaveClass('is-view-cards');

    fireEvent.click(screen.getByRole('button', { name: 'Compact List View' }));
    expect(container.querySelector('.article-grid')).toHaveClass('is-view-list');
    expect(window.localStorage.getItem('news_unbiased_view_mode')).toBe('list');

    fireEvent.click(screen.getByRole('button', { name: 'Headline-Only View' }));
    expect(container.querySelector('.article-grid')).toHaveClass('is-view-headlines');
    expect(window.localStorage.getItem('news_unbiased_view_mode')).toBe('headlines');

    // No extra RSS requests triggered by view switching
    expect(fetchSpy.mock.calls.length).toBe(callsBeforeToggle);
  });

  test('renders filters, sorting, active pills, URL sync, coverage diversity, and expandable timeline', async () => {
    jest.spyOn(global, 'fetch').mockImplementation((url, opts) => {
      const urlStr = String(url);
      if (urlStr.includes('/articles/coverage')) {
        return Promise.resolve(
          jsonResponse({
            anchor_link: 'https://www.thehindu.com/story-1',
            total_articles: 4,
            related_article_count: 3,
            distinct_publishers: 3,
            distinct_parent_organizations: 2,
            indian_publishers: 2,
            international_publishers: 1,
            country_distribution: [
              { country_code: 'IN', country_name: 'India', publisher_count: 2 },
              { country_code: 'UK', country_name: 'United Kingdom', publisher_count: 1 },
            ],
            publishers: [
              { name: 'The Hindu', parent_organization: 'The Hindu Group', country_code: 'IN', country_name: 'India', is_indian: true, article_count: 2, ownership_known: true },
              { name: 'BBC News', parent_organization: 'BBC', country_code: 'UK', country_name: 'United Kingdom', is_indian: false, article_count: 1, ownership_known: true },
            ],
            related_articles: [
              {
                title: 'BBC follow-up report',
                link: 'https://feeds.bbci.co.uk/story-1',
                source: 'BBC News',
                parent_organization: 'BBC',
                country_code: 'UK',
                country_name: 'United Kingdom',
                is_indian: false,
                published: '2026-12-20T12:00:00Z',
              },
            ],
            limited_coverage: false,
            notice: 'Coverage count reflects reporting breadth across collected sources, not factual accuracy or credibility.',
            last_updated: '2026-12-20T12:05:00Z',
          })
        );
      }
      if (urlStr.includes('/articles/timeline')) {
        return Promise.resolve(
          jsonResponse({
            article_id: null,
            status: 'completed',
            source_count: 2,
            has_ai_context: false,
            insufficient_data: false,
            events: [
              {
                event_id: 'evt_1',
                timestamp: '2026-12-18T10:00:00Z',
                headline: 'Draft bill introduced',
                summary: 'Initial proposal tabled.',
                development_type: 'initial',
                confirmation_status: 'single_source',
                publishers: ['The Hindu'],
                supporting_articles: [
                  { title: 'Draft bill introduced', link: 'https://www.thehindu.com/draft', source: 'The Hindu', published: '2026-12-18T10:00:00Z' },
                ],
                is_latest: false,
              },
              {
                event_id: 'evt_2',
                timestamp: '2026-12-20T12:00:00Z',
                headline: 'Bill approved after debate',
                summary: 'Passed by majority vote.',
                development_type: 'update',
                confirmation_status: 'multiple_sources',
                publishers: ['BBC News', 'The Hindu'],
                supporting_articles: [
                  { title: 'Bill approved', link: 'https://feeds.bbci.co.uk/story-1', source: 'BBC News', published: '2026-12-20T12:00:00Z' },
                ],
                is_latest: true,
              },
            ],
            context: {},
          })
        );
      }
      if (urlStr.includes('/articles/analyze')) {
        return Promise.resolve(
          jsonResponse({
            article_id: 1,
            status: 'completed',
            summary: 'Concise neutral summary.',
            bias_score: 12,
            is_political: false,
            key_indicators: [],
          })
        );
      }
      if (urlStr.includes('/homepage')) {
        return Promise.resolve(
          jsonResponse({
            query: 'Top Stories',
            total_articles: 1,
            skip: 0,
            limit: 15,
            articles: [
              {
                id: null,
                title: 'Parliament passes privacy bill',
                link: 'https://www.thehindu.com/story-1',
                published: '2026-12-20T12:00:00Z',
                source: 'The Hindu',
              },
            ],
            available_publishers: ['BBC News', 'The Hindu'],
            available_countries: ['IN', 'UK'],
          })
        );
      }
      if (urlStr.includes('/categories')) {
        return Promise.resolve(jsonResponse({ default_category: 'latest', categories: [] }));
      }
      return Promise.resolve(jsonResponse({ images: {}, images_by_link: {}, pending_links: [], failed_links: [] }));
    });

    render(<App />);
    await screen.findByText('Parliament passes privacy bill');

    // Apply publisher country filter -> URL syncs & active pill renders
    fireEvent.change(screen.getByLabelText('Publisher country'), { target: { value: 'IN' } });
    await waitFor(() => {
      expect(window.location.search).toContain('country=IN');
    });
    expect(screen.getByRole('button', { name: /Publisher: India ×/i })).toBeInTheDocument();

    // Open article -> Coverage Diversity & Story Timeline render
    fireEvent.click(screen.getByText('Parliament passes privacy bill'));
    await screen.findByText('Coverage Diversity');
    await screen.findByText('Story Timeline & Context');
    await screen.findByText('Bill approved after debate');
    expect(screen.getByText('Passed by majority vote.')).toBeInTheDocument();

    // Expand earlier timeline entry
    fireEvent.click(screen.getByText('Draft bill introduced'));
    expect(screen.getByText('Initial proposal tabled.')).toBeInTheDocument();

    // Expand related coverage articles
    fireEvent.click(screen.getByRole('button', { name: /View 1 related article/i }));
    expect(screen.getByText('BBC follow-up report')).toBeInTheDocument();
  });
});
