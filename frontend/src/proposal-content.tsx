import { useState } from 'react';
import {
  Clock,
  GitCompare,
  Globe,
  History,
  LockKeyhole,
  MessageSquare,
  Mic,
  Send,
  Users,
} from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { useUnsavedChanges } from './navigation';
import { Status } from './ui';
import {
  authorNames,
  fields,
  requiredFields,
  type ActionProps,
  type Content,
  type Proposal,
  type Version,
} from './proposal-model';

const labels = { ...fields, authors: 'Авторы', committee_notes: 'Материалы для комитета' };
type Item = keyof typeof labels;

function value(proposal: Proposal, version: Content, key: Item) {
  if (key === 'authors') return authorNames(proposal, version);
  if (key === 'duration_minutes') return version[key] ? `${version[key]} мин` : '';
  return version[key];
}

function visibleFields(proposal: Proposal): Item[] {
  return [...requiredFields, 'authors', ...(proposal.role === 'speaker' ? [] : ['committee_notes' as const])];
}

function Description({ proposal, version, items }: { proposal: Proposal; version: Version; items: Item[] }) {
  return (
    <dl className="proposal-description">
      {items.map((key) => (
        <div key={key}>
          <dt>{labels[key]}</dt>
          <dd className="proposal-copy">
            {value(proposal, version, key) || <span className="muted">Не указано</span>}
          </dd>
        </div>
      ))}
    </dl>
  );
}

export function ProposalText({ proposal }: { proposal: Proposal }) {
  const version = proposal.current_version;
  const { duration_minutes, format, language } = version;
  return (
    <section className="panel proposal-section proposal-description-panel">
      <h2>О докладе</h2>
      {(duration_minutes || format || language) && (
        <div className="proposal-tags">
          {format && (
            <span className="proposal-tag">
              <Mic size={15} />
              {format}
            </span>
          )}
          {duration_minutes && (
            <span className="proposal-tag">
              <Clock size={15} />
              {duration_minutes} мин
            </span>
          )}
          {language && (
            <span className="proposal-tag">
              <Globe size={15} />
              {language}
            </span>
          )}
        </div>
      )}
      <Description
        proposal={proposal}
        version={version}
        items={['abstract', 'public_description', 'audience', 'benefit', 'authors']}
      />
      {proposal.role !== 'speaker' && (
        <div className="proposal-private">
          <h3>
            <LockKeyhole size={17} />
            Материалы для комитета
          </h3>
          <p className="proposal-copy">{version.committee_notes || 'Дополнительных материалов нет.'}</p>
        </div>
      )}
    </section>
  );
}

export function RevisionDiff({ proposal }: { proposal: Proposal }) {
  const current = proposal.current_version;
  const approved = proposal.versions.find((v) => v.version === proposal.approved_version);
  if (!approved || current.version === approved.version) return null;
  return (
    <section className="panel proposal-section proposal-changes">
      <h2>
        <GitCompare size={20} />
        Предложенные правки
      </h2>
      <p className="muted">
        Версия {current.version} на согласовании. Изменения показаны относительно согласованной версии{' '}
        {approved.version}.
      </p>
      <Changes proposal={proposal} first={approved} second={current} firstLabel={`Согласовано · версия ${approved.version}`} secondLabel={`Предлагается · версия ${current.version}`} />
    </section>
  );
}

function Changes({proposal, first, second, firstLabel, secondLabel}: {
  proposal: Proposal;
  first: Content;
  second: Content;
  firstLabel: string;
  secondLabel: string;
}) {
  const changed = visibleFields(proposal).filter((key) =>
    key === 'authors' ? JSON.stringify(first.authors) !== JSON.stringify(second.authors) : first[key] !== second[key],
  );
  return (
    <>
      {changed.map((key) => (
        <div className="proposal-entry" key={key}>
          <h3>{labels[key]}</h3>
          <div className="proposal-diff">
            {[first, second].map((version, index) => (
              <div key={index}>
                <div className="proposal-caption">{index ? secondLabel : firstLabel}</div>
                <p className="proposal-copy">{value(proposal, version, key) || 'Не указано'}</p>
              </div>
            ))}
          </div>
        </div>
      ))}
      {!changed.length && <p className="proposal-caption">В видимой части заявки изменений нет.</p>}
    </>
  );
}

export function StaleComparison({ latest, local }: { latest: Proposal; local: Content }) {
  return (
    <>
      <div className="actions">
        <Status status={latest.status} />
        <span className="proposal-caption">Сейчас в кабинете версия {latest.version}</span>
      </div>
      <Changes proposal={latest} first={latest.current_version} second={local}
        firstLabel="Сейчас в кабинете" secondLabel="В этой вкладке" />
    </>
  );
}

export function Versions({ proposal }: { proposal: Proposal }) {
  if (proposal.versions.length < 2) return null;
  const ordered = [...proposal.versions].sort((a, b) => b.version - a.version);
  function label(version: Version) {
    if (version.discussion_allowed === false) return 'Личный черновик';
    if (version.approval === 'rejected') return 'Правки отклонены';
    if (version.approval === 'pending') return 'На согласовании';
    if (proposal.version === version.version) return 'Текущая';
    return proposal.approved_version === version.version ? 'Согласованная' : 'Архив';
  }
  return (
    <section className="panel proposal-section">
      <h2>
        <History size={20} />
        История версий
      </h2>
      {ordered.map((version) => (
        <details className="proposal-details" key={version.version}>
          <summary>
            Версия {version.version} · {label(version)}
            <span className="proposal-caption">{dateTime(version.created_at)}</span>
          </summary>
          <Description proposal={proposal} version={version} items={visibleFields(proposal)} />
        </details>
      ))}
    </section>
  );
}

type Channel = 'speaker' | 'internal';

export function Discussion({ proposal, busy, run }: ActionProps) {
  const user = useUser();
  const speaker = proposal.role === 'speaker';
  const [channel, setChannel] = useState<Channel>(speaker ? 'speaker' : 'internal');
  // Keep the text in each channel separate to prevent accidental publication of internal comments.
  const [drafts, setDrafts] = useState({ speaker: '', internal: '' });
  useUnsavedChanges(!!(drafts.speaker || drafts.internal));
  const publishedVersions = proposal.versions.filter((v) => v.discussion_allowed !== false);
  const [version, setVersion] = useState(proposal.version);
  const allow = can(user, speaker ? 'discussion.speaker' : 'discussion.internal', proposal.round.edition_id);
  const messages = proposal.messages.filter((message) => message.visibility === channel);
  const text = drafts[channel].trim();
  if (proposal.status === 'draft' || !publishedVersions.length) return null;
  if (!allow && !proposal.messages.length) return null;

  return (
    <section className="panel proposal-section">
      <h2>
        <MessageSquare size={20} />
        {speaker ? 'Обсуждение с комитетом' : 'Обсуждение'}
      </h2>
      {!speaker && (
        <div className="proposal-switch" role="group" aria-label="Участники обсуждения">
          {(['internal', 'speaker'] as const).map((item) => (
            <button
              type="button"
              key={item}
              disabled={busy}
              aria-pressed={channel === item}
              onClick={() => setChannel(item)}
            >
              {item === 'speaker' ? <Users size={15} /> : <LockKeyhole size={15} />}
              {item === 'speaker' ? 'Со спикером' : 'Внутри комитета'}
              <span>{proposal.messages.filter((message) => message.visibility === item).length}</span>
            </button>
          ))}
        </div>
      )}
      {messages.map((message, index) => {
        const me = message.author_id === user.id;
        const name = me
          ? 'Вы'
          : speaker
            ? 'Программный комитет'
            : (message.author_id && proposal.names[message.author_id]) ||
              (message.author_id === proposal.speaker_id ? 'Спикер' : 'Участник комитета');
        return (
          <article className={`proposal-message${me ? ' mine' : ''}`} key={`${message.created_at}-${index}`}>
            <div className="proposal-between">
              <strong>{name}</strong>
              <span className="proposal-caption">
                Версия {message.version} · {dateTime(message.created_at)}
              </span>
            </div>
            <p className="proposal-copy">{message.body}</p>
          </article>
        );
      })}
      {messages.length === 0 && <p className="proposal-caption">В этом обсуждении пока нет сообщений.</p>}
      {allow && (
        <form
          className="proposal-section"
          onSubmit={async (event) => {
            event.preventDefault();
            if (
              text &&
              (await run({
                path: `/api/proposals/${proposal.id}/messages`,
                body: { body: text, visibility: channel, version },
                success: 'Сообщение отправлено.',
              }))
            )
              setDrafts((prev) => ({ ...prev, [channel]: '' }));
          }}
        >
          <label>
            {speaker
              ? 'Сообщение комитету'
              : channel === 'speaker'
                ? 'Сообщение спикеру'
                : 'Внутренний комментарий'}
            <textarea
              disabled={busy}
              rows={3}
              maxLength={12000}
              value={drafts[channel]}
              onChange={(event) => setDrafts({ ...drafts, [channel]: event.target.value })}
              placeholder={
                speaker
                  ? 'Задайте вопрос или ответьте на замечания'
                  : channel === 'speaker'
                    ? 'Этот текст увидит спикер'
                    : 'Виден только комитету и назначенным рецензентам'
              }
            />
          </label>
          <div className="proposal-between">
            {publishedVersions.length > 1 ? (
              <label className="proposal-version-select">
                <select
                  value={version}
                  disabled={busy}
                  aria-label="Версия для обсуждения"
                  onChange={(event) => setVersion(Number(event.target.value))}
                >
                  {[...publishedVersions].reverse().map((v) => (
                    <option key={v.version} value={v.version}>
                      Версия {v.version}
                      {v.version === proposal.version ? ' · текущая' : ''}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              <span className="proposal-caption">Версия {version}</span>
            )}
            <button type="submit" className="btn primary" disabled={busy || !text}>
              <Send size={16} />
              {speaker ? 'Отправить' : channel === 'speaker' ? 'Отправить спикеру' : 'Отправить комитету'}
            </button>
          </div>
        </form>
      )}
    </section>
  );
}
