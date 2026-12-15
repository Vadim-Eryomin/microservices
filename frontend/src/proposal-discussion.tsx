import { useState } from 'react';
import { LockKeyhole, MessageSquare, Send, Users } from 'lucide-react';
import { can, dateTime, useUser } from './api';
import { useUnsavedChanges } from './navigation';
import { type ActionProps } from './proposal-model';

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
