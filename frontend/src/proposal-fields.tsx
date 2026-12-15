import { LockKeyhole, UserPlus, X } from 'lucide-react';
import { fields } from './proposal-model';
import { type Editor } from './use-proposal-editor';

type Field = keyof typeof fields;
type TextField = Exclude<Field, 'duration_minutes'>;
const hints: Record<TextField, string> = {
  title: 'Как ускорить сборку',
  abstract: 'В двух-трёх предложениях опишите тему и главную мысль.',
  public_description: 'Что будет в программе доклада? Этот текст увидят участники конференции.',
  audience: 'Кому пригодится доклад?',
  benefit: 'Что участники смогут сделать после выступления?',
  format: 'Например, доклад',
  language: 'Например, русский',
};

export function ProposalFields({ editor }: { editor: Editor }) {
  const {
    user,
    names,
    setContent,
    setAuthorError,
    email,
    setEmail,
    content,
    missing,
    busy,
    checking,
    validating,
    disabled,
    addAuthor,
    authorError,
    proposal,
  } = editor;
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
          Соавтору нужен аккаунт. Все авторы, включая авторов прошлых версий, исключаются из рецензирования
          этой заявки.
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
  );
}
