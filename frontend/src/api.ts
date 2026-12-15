import { createContext, useCallback, useRef, useContext, useEffect, useState } from 'react';

export type User = {
  id: string;
  email: string;
  display_name: string;
  permissions: { name: string; edition_id: string }[];
};
export type Round = {
  id: string;
  edition_id: string;
  title: string;
  status: string;
  deadline: string;
  pending_deadlines?: number;
  min_reviews: number;
  confirmation_days: number | null;
  criteria: string[];
};
export type Edition = Pick<Round, 'edition_id' | 'title'>;
export const Session = createContext<User | null>(null);
export const useUser = () => {
  const user = useContext(Session);
  if (!user) throw new Error('Войдите в аккаунт');
  return user;
};
export function can(user: User, name: string, edition?: string) {
  return user.permissions.some(
    (p) => p.name === name && (!edition || p.edition_id === '*' || p.edition_id === edition),
  );
}
export function dateTime(iso: string) {
  return new Date(iso)
    .toLocaleString('ru-RU', {
      day: 'numeric',
      month: 'long',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      timeZoneName: 'short',
    })
    .replace(/в (\d\d?:\d\d) (GMT\S*)/, 'в $1 $2');
}
const key = 'section.token';
export const loggedIn = () => !!sessionStorage.getItem(key);
export function signOut() {
  sessionStorage.removeItem(key);
  localStorage.removeItem('cfp-access-token');
}
export async function authenticate(path: string, body: unknown) {
  const response = await api<{ access_token: string }>('/auth/' + path, 'POST', body);
  signOut();
  sessionStorage.setItem(key, response.access_token);
}

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function api<T = unknown>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const anonymous =
    path.startsWith('/api/public/') || ['/auth/login', '/auth/register', '/auth/registration'].includes(path);
  const token = anonymous ? null : sessionStorage.getItem(key);
  const headers: Record<string, string> = {};
  if (token) headers.Authorization = 'Bearer ' + token;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const command = method !== 'GET' && path.startsWith('/api/');
  if (command)
    headers['Idempotency-Key'] = Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) =>
      x.toString(16).padStart(2, '0'),
    ).join('');
  for (let attempt = 0; ; attempt++) {
    let response: Response;
    try {
      response = await fetch(path, {
        method,
        headers,
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(12000),
      });
    } catch {
      if (!attempt && (command || method === 'GET')) continue;
      throw new Error('Нет ответа от сервера. Проверьте соединение и обновите данные.');
    }
    const result = await response.json().catch(() => null);
    if (response.ok && result !== null) return result;
    if (response.status === 401 && token && token === sessionStorage.getItem(key)) {
      signOut();
      window.dispatchEvent(new Event('session-expired'));
      throw new Error('Сессия истекла. Войдите ещё раз.');
    }
    if (response.status === 429) throw new Error('Слишком много запросов. Попробуйте через минуту.');
    if (typeof result?.detail === 'string') throw new ApiError(response.status, result.detail);
    throw new Error('Сервис временно недоступен. Повторите попытку.');
  }
}

export function useLoad<T>(path: string) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState('');
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let active = true;
    setError('');
    setData(undefined);
    api<T>(path)
      .then((value) => {
        if (active) setData(value);
      })
      .catch((reason) => {
        if (active) setError(reason.message);
      });
    return () => {
      active = false;
    };
  }, [path, attempt]);
  return { data, error, retry: () => setAttempt((n) => n + 1) };
}

export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function run(action: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError('');
    try {
      await action();
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Действие не выполнено');
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

export function useResource<T>(path: string) {
  const [data, setData] = useState<T>();
  const [failure, setFailure] = useState('');
  const [loading, setLoading] = useState(true);
  const request = useRef(0);
  const refresh = useCallback(async () => {
    const current = ++request.current;
    setLoading(true);
    setFailure('');
    try {
      const result = await api<T>(path);
      if (request.current === current) setData(result);
    } catch (reason) {
      if (request.current === current) {
        setData(undefined);
        setFailure(reason instanceof Error ? reason.message : 'Не удалось получить данные.');
      }
    } finally {
      if (request.current === current) setLoading(false);
    }
  }, [path]);
  useEffect(() => {
    void refresh();
    return () => {
      request.current++;
    };
  }, [refresh]);
  return { data, failure, loading, refresh };
}
