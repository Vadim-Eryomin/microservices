import { useEffect, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import { ArrowDown, CircleCheck, Info, RefreshCw, User } from 'lucide-react';
import { api, useResource, ApiError, can, dateTime, useUser, type Round } from './api';
import { Failure, Loading, Status } from './ui';
import { usePageChanges } from './navigation';
import { Discussion } from './proposal-discussion';
import { ProposalText, RevisionDiff, StaleComparison, Versions } from './proposal-content';
import { DecisionActions } from './proposal-decisions';
import { Decisions, Delivery } from './proposal-history';
import { SpeakerActions } from './proposal-speaker';
import { AcceptanceConflict } from './proposal-conflicts';
import { ProposalEditor } from './proposal-editor';
import {
  BackLink,
  isOpen,
  type ActionProps,
  type Command,
  type Proposal,
  type Version,
} from './proposal-model';
import { Assignments } from './proposal-assignments';
import { ReviewerActions, Reviews } from './proposal-reviews';

import './proposal.css';

export function NewProposal({ round }: { round: Round }) {
  const user = useUser();
  const navigate = useNavigate();
  if (!isOpen(round) || !can(user, 'proposal.submit', round.edition_id)) {
    return (
      <div className="proposal-page stack">
        <BackLink />
        <section className="panel proposal-section">
          <h1>Подача недоступна</h1>
          <p>{isOpen(round) ? 'Для этого выпуска нужен доступ спикера.' : 'Приём заявок закрыт.'}</p>
        </section>
      </div>
    );
  }
  return (
    <ProposalEditor
      key={round.id}
      round={round}
      onCancel={() => navigate('/proposals')}
      onSaved={(id, notice, error) =>
        navigate(`/proposals/${id}/show`, { replace: true, state: { notice, error } })
      }
    />
  );
}

export function ProposalShow() {
  const { pid = '' } = useParams();
  const user = useUser();
  const { search } = useLocation();
  const role = new URLSearchParams(search).get('role') === 'reviewer' ? '?role=reviewer' : '';
  return (
    <ProposalPage
      key={`${user.id}-${pid}${role}`}
      path={`/api/proposals/${encodeURIComponent(pid)}${role}`}
    />
  );
}

function ProposalPage({ path }: { path: string }) {
  const user = useUser();
  const location = useLocation();
  const navigate = useNavigate();
  const { data: proposal, failure, loading, refresh } = useResource<Proposal>(path);
  const [editing, setEditing] = useState(false);
  const changes = usePageChanges();
  const [pending, setPending] = useState(false);
  const [left, setLeft] = useState(false);
  const [notice, setNotice] = useState<string>(location.state?.notice || '');
  const [error, setError] = useState<string>(location.state?.error || '');
  const [stale, setStale] = useState<Version>();
  const busy = loading || pending;

  useEffect(() => {
    if (location.state?.notice || location.state?.error)
      navigate(location.pathname, { replace: true, state: null });
  }, [location, navigate]);

  useEffect(() => {
    if (!proposal || busy || editing || left) return;
    const deadline =
      proposal.status === 'accepted'
        ? proposal.confirmation_deadline
        : proposal.round.status === 'open'
          ? proposal.round.deadline
          : null;
    const remaining = deadline ? Date.parse(deadline) - Date.now() : 0;
    const delivering =
      proposal.notifications?.some((item) => item.status === 'pending') ||
      ['notifying', 'releasing_slot', 'notifying_release'].includes(proposal.participation?.state ?? '');
    const delay = delivering ? 6000 : remaining > 0 ? Math.min(remaining + 500, 2_147_483_647) : 0;
    if (!delay) return;
    const whenIdle = () => {
      if (changes.hasChanges()) timer = window.setTimeout(whenIdle, 6000);
      else void refresh();
    };
    let timer = window.setTimeout(whenIdle, delay);
    return () => window.clearTimeout(timer);
  }, [proposal, busy, editing, left, refresh, changes]);

  async function run({ path, method = 'POST', body, success, leave }: Command) {
    if (busy) return false;
    setPending(true);
    setNotice('');
    setError('');
    setStale(undefined);
    try {
      await api(path, method, body);
      if (leave) setLeft(true);
      else await refresh();
      setNotice(success);
      return true;
    } catch (reason) {
      if (proposal && path.endsWith('/submit') && reason instanceof ApiError && reason.status === 409) {
        setStale(proposal.current_version);
        setError('Заявка не подана из этой вкладки. Проверьте актуальные данные перед повторной подачей.');
        await refresh();
        window.scrollTo(0, 0);
      } else setError(reason instanceof Error ? reason.message : 'Не удалось выполнить действие.');
      return false;
    } finally {
      setPending(false);
    }
  }

  if (left)
    return (
      <div className="proposal-page stack">
        <BackLink />
        <p className="notice" role="status">
          {notice}
        </p>
      </div>
    );
  if (failure)
    return (
      <div className="proposal-page stack">
        <BackLink />
        <Failure error={failure} retry={refresh} />
      </div>
    );
  if (!proposal) return <Loading />;

  const { role, round, current_version: current, names, speaker_id, status, version } = proposal;
  const allowed = (permission: string) => can(user, permission, round.edition_id);
  const speaker = role === 'speaker' && speaker_id === user.id && allowed('proposal.submit');
  const author = speaker_id === user.id || proposal.versions.some((v) => v.authors.includes(user.id));
  const coordinator = role === 'coordinator' && !author && allowed('proposal.manage');
  const reviewer = role === 'reviewer' && !author && allowed('review.assignment.view');
  if (!speaker && !coordinator && !reviewer)
    return (
      <div className="proposal-page stack">
        <BackLink />
        <p className="error" role="alert">
          У вас нет доступа к этой заявке.
        </p>
      </div>
    );
  const assigned =
    reviewer ||
    (coordinator && proposal.assignments?.some((a) => a.reviewer_id === user.id && a.status === 'assigned'));
  const mayRecuse =
    assigned &&
    ['in_review', 'revision_pending'].includes(status) &&
    allowed('review.assignment.view') &&
    allowed('review.submit');
  const reviewing = mayRecuse && status === 'in_review';
  const props: ActionProps = { proposal, busy, run };

  if (editing && speaker && allowed('proposal.edit'))
    return (
      <ProposalEditor
        proposal={proposal}
        round={round}
        onCancel={() => {
          setEditing(false);
          window.scrollTo(0, 0);
        }}
        onSaved={(_id, result, failure) => {
          setNotice(result);
          setError(failure || '');
          setStale(undefined);
          setEditing(false);
          void refresh();
          window.scrollTo(0, 0);
        }}
      />
    );

  return (
    <div className="proposal-page stack">
      <div className="proposal-between">
        <BackLink />
        <button
          className="btn small"
          disabled={busy}
          onClick={() => {
            if (!changes.confirmLeave()) return;
            setNotice('');
            setError('');
            setStale(undefined);
            void refresh();
          }}
        >
          <RefreshCw size={15} />
          Обновить
        </button>
      </div>
      <header className="proposal-head">
        <div className="actions">
          <Status status={status} />
          <span className="proposal-caption">{round.title}</span>
        </div>
        <h1>{current.title || 'Без названия'}</h1>
        <div className="proposal-meta">
          <span>
            <User size={16} />
            {names[speaker_id] || (speaker ? user.display_name : 'Спикер')}
          </span>
          <span>Версия {version}</span>
          <span>Обновлено {dateTime(proposal.updated_at)}</span>
        </div>
        {(mayRecuse || (coordinator && status === 'revision_pending' && allowed('decision.manage'))) && (
          <a className="proposal-shortcut" href="#proposal-actions">
            {reviewing ? 'К рецензии' : coordinator ? 'К согласованию' : 'К самоотводу'}
            <ArrowDown size={16} />
          </a>
        )}
      </header>
      {(notice || error) && (
        <div role={error ? 'alert' : 'status'} className={`proposal-flash ${error ? 'error' : 'notice'}`}>
          {error ? <Info size={18} /> : <CircleCheck size={18} />}
          {error || notice}
          <button
            type="button"
            className="proposal-icon-btn"
            aria-label="Закрыть сообщение"
            onClick={() => {
              setError('');
              setNotice('');
              setStale(undefined);
            }}
          >
            ×
          </button>
        </div>
      )}
      {stale && speaker && (
        <section className="panel proposal-section">
          <h2>Проверка перед подачей</h2>
          <StaleComparison latest={proposal} local={stale} />
        </section>
      )}
      <div className="proposal-grid">
        <div className={`stack proposal-main${reviewing ? ' proposal-reviewing' : ''}`}>
          {(speaker || coordinator) && <Decisions {...props} />}
          {status === 'revision_pending' && <RevisionDiff proposal={proposal} />}
          <ProposalText proposal={proposal} />
          {!speaker && <Reviews proposal={proposal} />}
          <Discussion key={version} {...props} />
          <Versions proposal={proposal} />
        </div>
        <aside className="stack" id="proposal-actions">
          {speaker && (
            <SpeakerActions
              {...props}
              onEdit={() => {
                if (!changes.confirmLeave()) return;
                setEditing(true);
                window.scrollTo(0, 0);
              }}
            />
          )}
          {mayRecuse && <ReviewerActions {...props} key={version} />}
          {reviewer && !mayRecuse && (
            <section className="panel proposal-section">
              <h2>Рецензирование</h2>
              <p>
                {status === 'revision_pending'
                  ? 'Оценка приостановлена до согласования правок.'
                  : status === 'in_review'
                    ? 'Вам доступен просмотр заявки.'
                    : 'Рецензирование завершено. Изменить оценку уже нельзя.'}
              </p>
            </section>
          )}
          {coordinator && (
            <>
              {proposal.acceptance_conflict && <AcceptanceConflict {...props} />}
              {['submitted', 'in_review'].includes(status) && <Assignments {...props} />}
              <DecisionActions {...props} key={`${status}-${version}`} />
              {!proposal.acceptance_conflict && <Delivery proposal={proposal} />}
            </>
          )}
        </aside>
      </div>
    </div>
  );
}
