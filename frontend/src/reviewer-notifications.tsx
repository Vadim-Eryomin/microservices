import { useEffect, useState } from 'react';
import { Bell, ChevronRight } from 'lucide-react';
import { useNavigate } from 'react-router-dom';
import { api, dateTime, useAction } from './api';
import { Failure } from './ui';

type AssignmentNotice = {
  event_id: string;
  proposal_id: string;
  title: string;
  conference: string;
  version: number;
  assigned_at: string;
  read_at: string | null;
};

const endpoint = '/api/reviewer-notifications';

export function ReviewerNotifications({ refresh }: { refresh: number }) {
  const [notices, setNotices] = useState<AssignmentNotice[]>([]);
  const [error, setError] = useState('');
  const [attempt, retry] = useState(0);
  const { run, busy, error: readError } = useAction();
  const navigate = useNavigate();

  useEffect(() => {
    let active = true;
    let fetching = false;
    async function update() {
      if (fetching || document.hidden) return;
      fetching = true;
      try {
        const rows = await api<AssignmentNotice[]>(endpoint);
        if (active) {
          setNotices(rows);
          setError('');
        }
      } catch (reason) {
        if (active) setError(reason instanceof Error ? reason.message : 'Не удалось получить уведомления.');
      } finally {
        fetching = false;
      }
    }
    void update();
    const timer = window.setInterval(update, 15000);
    document.addEventListener('visibilitychange', update);
    return () => {
      active = false;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  }, [attempt, refresh]);

  if (error) return <Failure error={error} retry={() => retry((n) => n + 1)} />;
  if (!notices.length) return null;
  const unread = notices.filter((n) => !n.read_at).length;
  return (
    <details className="assignments-notices">
      <summary>
        <Bell size={18} />
        {unread ? 'Новые назначения' : 'Уведомления о назначениях'}
        {!!unread && <span className="count">{unread}</span>}
        <ChevronRight className="indicator" size={18} />
      </summary>
      {readError && (
        <p className="error" role="alert">
          {readError}
        </p>
      )}
      {notices.map((notice) => (
        <button
          key={notice.event_id}
          className="list-item"
          type="button"
          disabled={busy}
          onClick={() =>
            run(async () => {
              if (!notice.read_at)
                await api(`${endpoint}/${encodeURIComponent(notice.event_id)}/read`, 'POST');
              navigate(`/proposals/${encodeURIComponent(notice.proposal_id)}/show?role=reviewer`);
            })
          }
        >
          <div className="grow">
            <small>
              {!notice.read_at && 'Новое · '}
              {notice.conference} · Версия {notice.version}
            </small>
            <strong>Вас назначили рецензентом доклада «{notice.title}»</strong>
            <small>{dateTime(notice.assigned_at)}</small>
          </div>
          <ChevronRight size={18} />
        </button>
      ))}
    </details>
  );
}
