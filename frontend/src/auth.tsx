import { ArrowLeft, ArrowRight, Eye, EyeOff } from 'lucide-react';
import { useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { authenticate, useAction, useLoad } from './api';
import { Microphone } from './artwork';
import { Failure, Loading, Logo } from './ui';

function safeNext(value: string | null) {
  return value && /^\/(proposals|rounds|groups)(\/[a-zA-Z0-9_-]+)*(\?role=reviewer)?$/.test(value)
    ? value
    : '/proposals';
}

export function AuthPage({ register }: { register: boolean }) {
  const [params] = useSearchParams();
  const next = safeNext(params.get('next'));
  const [visible, toggle] = useState(false);
  const info = useLoad<{ setup_required: boolean }>('/auth/registration');
  const setup = info.data?.setup_required;
  const { busy, error, run } = useAction();
  const navigate = useNavigate();
  const selected = next.endsWith('/apply');
  return (
    <main className="auth-page">
      <div className="auth-visual">
        <Logo />
        <div>
          <Microphone />
          <h2>Расскажите о&nbsp;своём опыте</h2>
        </div>
      </div>
      <div className="auth-content">
        <div className="auth-box stack">
          <Logo />
          <Link className="back" to="/">
            <ArrowLeft size={17} />К конференциям
          </Link>
          <h1>{register ? (setup ? 'Первый запуск' : 'Регистрация') : 'Вход в кабинет'}</h1>
          {params.has('expired') && <p className="notice">Сессия истекла. Войдите ещё раз.</p>}
          {selected && <p className="auth-hint">После входа вы вернётесь к выбранной конференции.</p>}
          {register && setup && (
            <p className="auth-hint">
              Сначала создайте аккаунт администратора. Для этого нужен ключ первого запуска от владельца
              сервера.
            </p>
          )}
          {register && !info.data ? (
            info.error ? (
              <Failure error={info.error} retry={info.retry} />
            ) : (
              <Loading />
            )
          ) : (
            <form
              className="stack"
              onSubmit={(event) => {
                event.preventDefault();
                const fields = Object.fromEntries(new FormData(event.currentTarget));
                void run(async () => {
                  await authenticate(register ? 'register' : 'login', fields);
                  navigate(setup && register ? '/groups' : next, { replace: true });
                });
              }}
            >
              {register && (
                <label>
                  Имя и фамилия
                  <input
                    name="display_name"
                    autoComplete="name"
                    required
                    maxLength={120}
                    placeholder="Как к вам обращаться"
                  />
                </label>
              )}
              <label>
                Электронная почта
                <input
                  type="email"
                  name="email"
                  autoComplete="email"
                  placeholder="name@example.com"
                  required
                />
              </label>
              <label>
                Пароль
                <span className="password">
                  <input
                    type={visible ? 'text' : 'password'}
                    name="password"
                    autoComplete={register ? 'new-password' : 'current-password'}
                    minLength={register ? 10 : 1}
                    maxLength={256}
                    placeholder={register ? 'Не менее 10 символов' : 'Введите пароль'}
                    required
                  />
                  <button
                    className="icon-btn"
                    type="button"
                    aria-label={visible ? 'Скрыть пароль' : 'Показать пароль'}
                    onClick={() => toggle(!visible)}
                  >
                    {visible ? <EyeOff /> : <Eye />}
                  </button>
                </span>
              </label>
              {register && setup && (
                <label>
                  Ключ первого запуска
                  <input
                    name="bootstrap_token"
                    type="password"
                    autoComplete="off"
                    required
                    minLength={32}
                    maxLength={256}
                  />
                </label>
              )}
              {error && (
                <p className="error" role="alert">
                  {error}
                </p>
              )}
              <button className="btn primary" disabled={busy}>
                {busy ? 'Подождите…' : register ? 'Создать аккаунт' : 'Войти'}
                <ArrowRight />
              </button>
            </form>
          )}
          <p className="auth-switch">
            {register ? 'Уже есть аккаунт?' : 'Нет аккаунта?'}{' '}
            <Link to={(register ? '/login' : '/register') + '?next=' + encodeURIComponent(next)}>
              {register ? 'Войти' : 'Зарегистрироваться'}
            </Link>
          </p>
        </div>
      </div>
    </main>
  );
}
