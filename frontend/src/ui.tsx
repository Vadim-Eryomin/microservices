import { AlertCircle, LoaderCircle, RotateCw } from 'lucide-react';
import { Link } from 'react-router-dom';

export const labels: Record<string, string> = {
  draft: 'Черновик',
  submitted: 'Подана',
  in_review: 'На рецензии',
  withdrawn: 'Отозвана',
  accepted: 'Принята',
  acceptance_replaced: 'Выбран другой доклад',
  releasing_slot: 'Освобождаем место',
  rejected: 'Отклонена',
  revision_requested: 'Нужна доработка',
  revision_pending: 'Правки на согласовании',
  confirmed: 'Участие подтверждено',
  declined: 'Участие отменено',
  declined_after_confirmation: 'Отказ после подтверждения',
  not_confirmed: 'Срок подтверждения истёк',
  decision_pending: 'Решение не опубликовано',
  open: 'Приём открыт',
  closed: 'Приём закрыт',
};
export function Status({ status }: { status: string }) {
  return <span className={'status s-' + status}>{labels[status] || 'Уточняем статус'}</span>;
}
export function Logo() {
  return (
    <Link className="logo" to="/" aria-label="Секция — главная">
      <svg viewBox="0 0 42 38" width="38" height="36" aria-hidden="true">
        <g transform="skewX(-13)" fill="currentColor">
          <rect x="6" y="13" width="7" height="18" rx="3.5" />
          <rect x="16" y="3" width="7" height="34" rx="3.5" />
          <rect x="26" y="9" width="7" height="22" rx="3.5" />
          <rect x="36" y="3" width="7" height="16" rx="3.5" />
        </g>
      </svg>
      Секция
    </Link>
  );
}
export function Loading() {
  return (
    <div className="loading" role="status">
      <LoaderCircle className="spin" size={22} />
      Загрузка…
    </div>
  );
}
export function Failure({ error, retry }: { error: string; retry: () => void }) {
  return (
    <div className="error actions" role="alert">
      <AlertCircle size={20} />
      {error}
      <button className="btn small" onClick={retry}>
        <RotateCw size={16} />
        Повторить
      </button>
    </div>
  );
}
