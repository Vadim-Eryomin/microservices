import { ArrowDown, ArrowLeft } from 'lucide-react';
import { StaleComparison } from './proposal-content';
import { useProposalEditor, type EditorProps } from './use-proposal-editor';
import { ProposalFields } from './proposal-fields';
import { ProposalProgress } from './proposal-progress';

export function ProposalEditor(props: EditorProps) {
  const editor = useProposalEditor(props);
  const {
    save,
    busy,
    leave,
    proposal,
    late,
    round,
    draft,
    staleId,
    staleNotice,
    latest,
    names,
    content,
    error,
    openLatest,
    compareLatest,
  } = editor;
  return (
    <form className="proposal-page stack" noValidate onSubmit={save} aria-busy={busy}>
      <button className="proposal-back" type="button" disabled={busy} onClick={leave}>
        <ArrowLeft size={16} />
        {proposal ? 'К заявке' : 'К заявкам'}
      </button>
      <header className="proposal-head">
        <h1>{proposal ? (late ? 'Предложить правки' : 'Редактирование заявки') : 'Новая заявка'}</h1>
        <p className="muted">{round.title}</p>
        <button
          type="button"
          className="proposal-back proposal-shortcut"
          onClick={() => document.getElementById('proposal-save')?.scrollIntoView()}
        >
          {draft ? 'К сохранению и подаче' : late ? 'К согласованию' : 'К сохранению'}
          <ArrowDown size={16} />
        </button>
      </header>
      {staleId && (
        <section className="panel proposal-section" tabIndex={-1} ref={staleNotice}>
          <div className="proposal-warning" role="alert">
            <h2>Проверьте актуальную заявку</h2>
            <p>
              Пока вы редактировали заявку, её состояние изменилось. Ввод остался в этой вкладке. Скопируйте
              нужные правки перед переходом к актуальной версии.
            </p>
          </div>
          {latest && (
            <StaleComparison latest={{ ...latest, names: { ...names, ...latest.names } }} local={content} />
          )}
          {content.committee_notes?.trim() && (
            <p className="proposal-caption">
              Закрытые материалы не показаны в сравнении. Ваш текст остался в поле «Дополнительная
              информация».
            </p>
          )}
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <div className="actions">
            <button type="button" className="btn primary" disabled={busy} onClick={openLatest}>
              Открыть актуальную заявку
            </button>
            <button type="button" className="btn" disabled={busy} onClick={() => compareLatest(staleId)}>
              {busy ? 'Сравниваем…' : 'Обновить сравнение'}
            </button>
          </div>
        </section>
      )}
      <div className="proposal-grid">
        <ProposalFields editor={editor} />
        <ProposalProgress editor={editor} />
      </div>
    </form>
  );
}
