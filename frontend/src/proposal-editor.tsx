import { useEffect, useRef, useState, type FormEvent } from 'react';
import {
  ArrowDown,
  ArrowLeft,
  CalendarClock,
  Check,
  ChevronRight,
  CircleCheck,
  Info,
  LockKeyhole,
  Save,
  Send,
  UserPlus,
  X,
} from 'lucide-react';
import { api, ApiError, can, dateTime, useUser, type Round } from './api';
import { useUnsavedChanges } from './navigation';
import { StaleComparison } from './proposal-content';
import { fields, isOpen, missingFields, requiredFields, type Content, type Proposal } from './proposal-model';

type EditorProps = {
  round: Round;
  proposal?: Proposal;
  onCancel: () => void;
  onSaved: (id: string, notice: string, error?: string) => void;
};

type Field = keyof typeof fields;
type TextField = Exclude<Field, 'duration_minutes'>;
type Saved = Pick<Proposal, 'id' | 'status' | 'version'> & { unchanged?: boolean };

const hints: Record<TextField, string> = {
  title: 'Как ускорить сборку',
  abstract: 'В двух-трёх предложениях опишите тему и главную мысль.',
  public_description: 'Что будет в программе доклада? Этот текст увидят участники конференции.',
  audience: 'Кому пригодится доклад?',
  benefit: 'Что участники смогут сделать после выступления?',
  format: 'Например, доклад',
  language: 'Например, русский',
};

function initialContent(proposal: Proposal | undefined, userId: string): Content {
  const version = proposal?.current_version;
  return {
    title: version?.title ?? '',
    abstract: version?.abstract ?? '',
    public_description: version?.public_description ?? '',
    audience: version?.audience ?? '',
    benefit: version?.benefit ?? '',
    format: version?.format ?? '',
    duration_minutes: version?.duration_minutes ?? null,
    language: version?.language ?? '',
    authors: version?.authors.includes(userId) ? version.authors : [userId, ...(version?.authors ?? [])],
  };
}

export function ProposalEditor({ round, proposal, onCancel, onSaved }: EditorProps) {
  const user = useUser();
  const draft = !proposal || proposal.status === 'draft';
  const [late, setLate] = useState(() => !isOpen(round));
  const [content, setContent] = useState(() => initialContent(proposal, user.id));
  const [names, setNames] = useState<Record<string, string>>({
    ...proposal?.names,
    [user.id]: user.display_name,
  });
  const [email, setEmail] = useState('');
  const [authorError, setAuthorError] = useState('');
  const [error, setError] = useState('');
  const [checking, setChecking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [validating, setValidating] = useState(false);
  const [staleId, setStaleId] = useState('');
  const [latest, setLatest] = useState<Proposal>();
  const staleNotice = useRef<HTMLElement>(null);
  const missing = missingFields(content);
  const disabled = busy || checking || !!staleId;
  const changed = Boolean(content.committee_notes?.trim()) ||
    JSON.stringify({...content, committee_notes: undefined}) !== JSON.stringify(initialContent(proposal, user.id));
  const guard = useUnsavedChanges(changed || Boolean(email));
  const leave = () => {
    if (guard.discard()) onCancel();
  };
  useEffect(() => {
    if (staleId) staleNotice.current?.focus();
  }, [staleId]);

  async function compareLatest(id: string) {
    setStaleId(id);
    setBusy(true);
    setError('');
    try {
      setLatest(await api<Proposal>(`/api/proposals/${id}`));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Не удалось загрузить текущую версию.');
    } finally {
      setBusy(false);
    }
  }

  async function addAuthor() {
    if (!email.trim() || disabled) return;
    if (content.authors.length >= 50) {
      setAuthorError('В заявке может быть до 50 авторов.');
      return;
    }
    setAuthorError('');
    setChecking(true);
    try {
      const person = await api<{ id: string; display_name: string }>('/auth/coauthors/resolve', 'POST', {
        email: email.trim(),
        edition_id: round.edition_id,
      });
      if (content.authors.includes(person.id)) {
        setAuthorError('Этот участник уже указан среди авторов.');
        return;
      }
      setNames((prev) => ({ ...prev, [person.id]: person.display_name }));
      setContent((prev) => ({ ...prev, authors: [...prev.authors, person.id] }));
      setEmail('');
    } catch (reason) {
      setAuthorError(reason instanceof Error ? reason.message : 'Не удалось найти соавтора.');
    } finally {
      setChecking(false);
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (disabled) return;
    setError('');
    const submit = draft && (event.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'submit';
    if (proposal && !submit && !changed) return;
    const requireComplete = submit || !draft;
    setValidating(requireComplete);
    if (requireComplete && missing.length) {
      document.getElementById(`proposal-${missing[0]}`)?.focus();
      return;
    }
    const duration = content.duration_minutes;
    if (duration !== null && (!Number.isSafeInteger(duration) || duration <= 0 || duration > 1440)) {
      setError('Укажите длительность в минутах целым числом от 1 до 1440.');
      document.getElementById('proposal-duration_minutes')?.focus();
      return;
    }
    if (email.trim()) {
      setAuthorError('Добавьте соавтора или очистите поле почты.');
      document.getElementById('proposal-email')?.focus();
      return;
    }
    if (!isOpen(round) && !late) {
      setLate(true);
      setError(
        draft
          ? 'Срок подачи истёк. Приём заявок закрыт.'
          : 'Приём завершён. Теперь правки нужно согласовать с комитетом.',
      );
      return;
    }
    if (draft && late) return;

    setBusy(true);
    let saved: Saved | undefined;
    try {
      const payload = {
        ...content,
        // A speaker cannot read previous committee materials. Omit blank replacements.
        committee_notes: content.committee_notes?.trim() || undefined,
        base_version: proposal?.version,
        expected_status: proposal?.status,
      };
      saved = proposal
        ? changed
          ? await api<Saved>(`/api/proposals/${proposal.id}/content`, 'PUT', payload)
          : proposal
        : await api<Saved>(`/api/rounds/${round.id}/proposals`, 'POST', payload);
      if (submit) {
        await api(`/api/proposals/${saved.id}/submit`, 'POST', {version: saved.version});
      }
      const notice = submit
        ? 'Заявка подана.'
        : saved.unchanged
          ? 'Изменений нет. Текущая версия сохранена.'
        : draft
          ? 'Черновик сохранён.'
          : saved.status === 'revision_pending'
            ? 'Правки отправлены на согласование.'
            : 'Новая версия сохранена.';
      guard.saved();
      onSaved(saved.id, notice);
    } catch (reason) {
      const message = reason instanceof Error ? reason.message : 'Не удалось сохранить заявку. Повторите попытку.';
      const id = saved?.id ?? proposal?.id;
      if (id && reason instanceof ApiError && reason.status === 409) {
        await compareLatest(id);
      } else if (saved) {
        // Continue from the existing draft even when submission failed after creation.
        guard.saved();
        onSaved(saved.id, '', `Не удалось подтвердить подачу. ${message}`);
      } else setError(message);
    } finally {
      setBusy(false);
    }
  }

  function fieldError(key: Field) {
    return validating && missing.includes(key);
  }

  function textField(key: TextField, rows?: number) {
    const props = {
      id: `proposal-${key}`,
      name: key,
      placeholder: hints[key],
      value: content[key],
      maxLength: key === 'title' ? 300 : rows ? 12000 : 120,
      'aria-invalid': fieldError(key),
      onChange: (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) =>
        setContent((prev) => ({ ...prev, [key]: event.target.value })),
    };
    return (
      <label>
        {fields[key]}
        {rows ? (
          <textarea {...props} rows={rows} />
        ) : (
          <input {...props} list={key === 'format' || key === 'language' ? `${key}-options` : undefined} />
        )}
        {fieldError(key) && <span className="proposal-invalid">Заполните это поле</span>}
      </label>
    );
  }

  return (
    <form className="proposal-page stack" noValidate onSubmit={save} aria-busy={busy}>
      <button className="proposal-back" type="button" disabled={busy} onClick={leave}>
        <ArrowLeft size={16} />
        {proposal ? 'К заявке' : 'К заявкам'}
      </button>
      <header className="proposal-head">
        <h1>{proposal ? (late ? 'Предложить правки' : 'Редактирование заявки') : 'Новая заявка'}</h1>
        <p className="muted">{round.title}</p>
        <button type="button" className="proposal-back proposal-shortcut" onClick={() => document.getElementById('proposal-save')?.scrollIntoView()}>
          {draft ? 'К сохранению и подаче' : late ? 'К согласованию' : 'К сохранению'}
          <ArrowDown size={16} />
        </button>
      </header>
      {staleId && (
        <section className="panel proposal-section" tabIndex={-1} ref={staleNotice}>
          <div className="proposal-warning" role="alert">
            <h2>Проверьте актуальную заявку</h2>
            <p>Пока вы редактировали заявку, её состояние изменилось. Ввод остался в этой вкладке. Скопируйте нужные правки перед переходом к актуальной версии.</p>
          </div>
          {latest && <StaleComparison latest={{...latest,names:{...names,...latest.names}}} local={content} />}
          {content.committee_notes?.trim() && <p className="proposal-caption">Закрытые материалы не показаны в сравнении. Ваш текст остался в поле «Дополнительная информация».</p>}
          {error && <p role="alert" className="error">{error}</p>}
          <div className="actions">
            <button type="button" className="btn primary" disabled={busy} onClick={() => {
              if (guard.discard()) onSaved(staleId, '');
            }}>Открыть актуальную заявку</button>
            <button type="button" className="btn" disabled={busy} onClick={() => compareLatest(staleId)}>
              {busy ? 'Сравниваем…' : 'Обновить сравнение'}
            </button>
          </div>
        </section>
      )}
      <div className="proposal-grid">
        <fieldset
          className="proposal-fields stack"
          disabled={busy}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && event.target instanceof HTMLInputElement) event.preventDefault();
          }}
        >
          <section className="panel proposal-section">
            <h2>О докладе</h2>
            {textField('title')}
            {textField('abstract', 3)}
            {textField('public_description', 4)}
          </section>
          <section className="panel proposal-section">
            <h2>Слушатели и формат</h2>
            {textField('audience', 2)}
            {textField('benefit', 3)}
            <div className="proposal-three">
              {textField('format')}
              <datalist id="format-options">
                {['Доклад', 'Мастер-класс', 'Круглый стол', 'Практикум'].map((value) => (
                  <option key={value} value={value} />
                ))}
              </datalist>
              <label>
                Длительность, мин
                <input
                  id="proposal-duration_minutes"
                  name="duration_minutes"
                  type="number"
                  inputMode="numeric"
                  placeholder="Например, 30"
                  min={1}
                  max={1440}
                  step={1}
                  value={content.duration_minutes ?? ''}
                  aria-invalid={fieldError('duration_minutes')}
                  onChange={(event) => {
                    const value = event.target.value;
                    setContent((prev) => ({ ...prev, duration_minutes: value ? Number(value) : null }));
                  }}
                />
                {fieldError('duration_minutes') && (
                  <span className="proposal-invalid">Целое число от 1 до 1440</span>
                )}
              </label>
              {textField('language')}
              <datalist id="language-options">
                {['Русский', 'Английский', 'Казахский'].map((value) => (
                  <option key={value} value={value} />
                ))}
              </datalist>
            </div>
          </section>
          <section className="panel proposal-section">
            <h2>Авторы</h2>
            <div className="proposal-tags">
              {content.authors.map((id) => (
                <span className="proposal-tag" key={id}>
                  {names[id] || 'Соавтор'}
                  {id === user.id ? (
                    ' · вы'
                  ) : (
                    <button
                      type="button"
                      aria-label={`Убрать соавтора ${names[id] || ''}`}
                      className="proposal-icon-btn"
                      onClick={() =>
                        setContent((prev) => ({
                          ...prev,
                          authors: prev.authors.filter((author) => author !== id),
                        }))
                      }
                    >
                      <X size={15} />
                    </button>
                  )}
                </span>
              ))}
            </div>
            <div className="proposal-inline">
              <label>
                Почта соавтора
                <input
                  type="email"
                  placeholder="Адрес из профиля соавтора"
                  id="proposal-email"
                  autoComplete="off"
                  disabled={checking}
                  value={email}
                  onChange={(event) => {
                    setEmail(event.target.value);
                    setAuthorError('');
                  }}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter') {
                      event.preventDefault();
                      void addAuthor();
                    }
                  }}
                />
              </label>
              <button type="button" className="btn" disabled={!email.trim() || disabled} onClick={addAuthor}>
                <UserPlus size={17} />
                {checking ? 'Поиск…' : 'Добавить'}
              </button>
            </div>
            {authorError && (
              <p className="error" role="alert">
                {authorError}
              </p>
            )}
            <p className="proposal-caption">
              Соавтору нужен аккаунт. Все авторы, включая авторов прошлых версий, исключаются из
              рецензирования этой заявки.
            </p>
          </section>
          <section className="panel proposal-section">
            <h2>
              <LockKeyhole size={19} />
              Материалы для комитета
            </h2>
            <label>
              Дополнительная информация{' '}
              <span className="proposal-caption">
                {proposal
                  ? 'Оставьте поле пустым, чтобы сохранить прежние материалы. Введённый текст заменит их.'
                  : 'Необязательно. После подачи материалы доступны только комитету и назначенным рецензентам.'}
              </span>
              <textarea
                name="committee_notes"
                rows={3}
                maxLength={12000}
                value={content.committee_notes ?? ''}
                placeholder="Ссылки на слайды, план выступления или пояснения"
                onChange={(event) => setContent((prev) => ({ ...prev, committee_notes: event.target.value }))}
              />
            </label>
          </section>
        </fieldset>
        <aside id="proposal-save" className="stack proposal-side">
          <section className="panel proposal-section">
            <div className="proposal-between">
              <h2>
                {missing.length ? (
                  'Готовность'
                ) : (
                  <>
                    <CircleCheck size={19} />
                    Всё заполнено
                  </>
                )}
              </h2>
              <strong>
                {requiredFields.length - missing.length} из {requiredFields.length}
              </strong>
            </div>
            <progress
              className="proposal-progress"
              value={requiredFields.length - missing.length}
              max={requiredFields.length}
              aria-label="Заполнено обязательных полей"
            />
            <p className="proposal-line">
              {late ? <Info size={18} /> : <CalendarClock size={18} />}
              {late
                ? draft
                  ? 'Приём заявок закрыт'
                  : 'Комитет рассмотрит новую версию. Пока идут обсуждения, предыдущая версия останется согласованной.'
                : `Приём до ${dateTime(round.deadline)}`}
            </p>
            {!late &&
              (!can(user, 'proposal.edit', round.edition_id) ? (
                <p className="proposal-warning">
                  Для изменения черновика после сохранения попросите у организаторов право на редактирование.
                </p>
              ) : (
                <p className="proposal-caption">
                  {draft
                    ? 'Черновик можно сохранить в любой момент. Для подачи заполните все восемь полей.'
                    : 'Обновлённая версия сразу заменит текущую. Рецензенты оценят её заново.'}
                </p>
              ))}
            {staleId && <p className="proposal-warning">Сохранение приостановлено. Сравнение с актуальной заявкой находится в начале страницы.</p>}
            {!staleId && error && (
              <p className="error" role="alert">
                {error}
              </p>
            )}
            {draft && !late && (
              <button className="btn primary" type="submit" value="submit" disabled={disabled}>
                <Send size={17} />
                Подать заявку
              </button>
            )}
            {(!draft || !late) && (
              <button
                className={draft ? 'btn' : 'btn primary'}
                type="submit"
                value="save"
                disabled={disabled || (!!proposal && !changed)}
              >
                {draft ? <Save size={17} /> : <Check size={17} />}
                {busy
                  ? 'Сохраняем…'
                  : draft
                    ? 'Сохранить черновик'
                    : late
                      ? 'Отправить на согласование'
                      : 'Сохранить изменения'}
              </button>
            )}
            <button type="button" className="proposal-cancel" onClick={leave} disabled={busy}>
              Отмена
            </button>
            {missing.length > 0 && (
              <div className="proposal-incomplete">
                <p className="proposal-caption">
                  {validating ? 'Заполните обязательные поля' : 'Осталось заполнить'}
                </p>
                <div className="proposal-missing">
                  {missing.map((key) => (
                    <button
                      key={key}
                      type="button"
                      onClick={() => document.getElementById(`proposal-${key}`)?.focus()}
                    >
                      {fields[key]}
                      <ChevronRight size={14} />
                    </button>
                  ))}
                </div>
              </div>
            )}
          </section>
          {round.criteria.length > 0 && (
            <section className="panel proposal-section">
              <h3>Критерии оценки</h3>
              <ul className="proposal-criteria">
                {round.criteria.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            </section>
          )}
        </aside>
      </div>
    </form>
  );
}
