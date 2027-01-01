// AURA Task Execution Engine (supports sequential steps, READ/CONTROL/ADMIN approval, emergency stop & persistence)
import { auraApi } from './AuraApi';

class TaskRunner {
  constructor() {
    this.cancelled = false;
    this.activeTask = null;
    this.onTaskUpdate = null;
    this.onRequireApproval = null;
  }

  async stopAll() {
    this.cancelled = true;
    try {
      await auraApi.emergencyStop();
    } catch (_e) {}
    if (this.activeTask) {
      this.activeTask.status = 'cancelled';
      this._emit();
      await this._persist();
    }
  }

  async resetStop() {
    this.cancelled = false;
    try {
      await auraApi.resetStop();
    } catch (_e) {}
  }

  _emit() {
    if (this.onTaskUpdate && this.activeTask) {
      this.onTaskUpdate({ ...this.activeTask, steps: [...this.activeTask.steps] });
    }
  }

  async _persist() {
    if (!this.activeTask) return;
    try {
      await auraApi.saveTask(this.activeTask);
    } catch (_e) {}
  }

  /** Optional helper that plans via local Ollama (with cloud fallback) and streams status updates. */
  async planAndRun(goalText, aiConfig = {}, onPlanReady = null) {
    const plan = await auraApi.planTask({
      task: goalText,
      provider: aiConfig.provider,
      apiKey: aiConfig.apiKey || undefined,
      model: aiConfig.model,
      ollamaUrl: aiConfig.ollamaUrl,
      fallbackProvider: aiConfig.fallbackProvider,
      fallbackModel: aiConfig.fallbackModel,
      fallbackApiKey: aiConfig.fallbackApiKey || undefined,
    });
    if (onPlanReady) onPlanReady(plan);
    return this.runSteps(goalText, plan.steps || [], plan.planner || 'router');
  }

  async runSteps(title, steps, planner = 'router') {
    await this.resetStop();
    this.activeTask = {
      id: `task_${Date.now()}`,
      title,
      planner,
      status: 'running',
      steps: steps.map((s, idx) => ({
        ...s,
        id: s.id || `step_${idx + 1}`,
        status: 'pending',
        output: null,
        error: null,
      })),
      result_summary: '',
      error: '',
      retries: 0,
    };
    this._emit();
    await this._persist();

    const summaries = [];

    for (let i = 0; i < this.activeTask.steps.length; i++) {
      if (this.cancelled) {
        this.activeTask.status = 'cancelled';
        this.activeTask.result_summary = 'Stopped by user.';
        this._emit();
        await this._persist();
        return { ok: false, cancelled: true, spoken: 'Stopped.', task: this.activeTask };
      }

      const step = this.activeTask.steps[i];
      let confirmed = false;

      if (step.requiresConfirmation || step.permission === 'ADMIN') {
        this.activeTask.status = 'waiting_approval';
        step.status = 'waiting_approval';
        this._emit();
        await this._persist();

        confirmed = await this._requestApproval(step);
        if (!confirmed || this.cancelled) {
          step.status = 'cancelled';
          this.activeTask.status = 'cancelled';
          this.activeTask.result_summary = `Cancelled before "${step.description}".`;
          this._emit();
          await this._persist();
          return { ok: false, cancelled: true, spoken: 'Okay, I cancelled that action.', task: this.activeTask };
        }
        this.activeTask.status = 'running';
      }

      step.status = 'running';
      this._emit();

      try {
        const res = await auraApi.executeStep(step, confirmed, this.activeTask.id);
        if (res.status === 'cancelled') {
          step.status = 'cancelled';
          this.activeTask.status = 'cancelled';
          this.activeTask.result_summary = 'Stopped immediately.';
          this._emit();
          await this._persist();
          return { ok: false, cancelled: true, spoken: 'Stopped immediately.', task: this.activeTask };
        }

        if (res.status === 'completed') {
          step.status = 'completed';
          step.output = res.result;
          summaries.push(res.spokenSummary || 'Done.');
        } else {
          step.status = 'failed';
          step.error = res.error || 'Step failed';
          this.activeTask.status = 'failed';
          this.activeTask.error = step.error;
          this.activeTask.result_summary = res.spokenSummary || step.error;
          this._emit();
          await this._persist();
          return { ok: false, spoken: res.spokenSummary || `Couldn't complete: ${step.error}`, task: this.activeTask };
        }
      } catch (err) {
        step.status = 'failed';
        step.error = err.message;
        this.activeTask.status = 'failed';
        this.activeTask.error = err.message;
        this.activeTask.result_summary = err.message;
        this._emit();
        await this._persist();
        return { ok: false, spoken: `I ran into an error: ${err.message}`, task: this.activeTask };
      }

      this._emit();
    }

    this.activeTask.status = 'completed';
    this.activeTask.result_summary = summaries.join(' ');
    this._emit();
    await this._persist();
    return {
      ok: true,
      spoken: summaries.join(' ') || 'All done.',
      task: this.activeTask,
    };
  }

  _requestApproval(step) {
    return new Promise((resolve) => {
      let settled = false;
      const done = (allowed) => {
        if (settled) return;
        settled = true;
        resolve(allowed);
      };
      if (this.onRequireApproval) {
        this.onRequireApproval({
          step,
          onApprove: () => done(true),
          onDeny: () => done(false),
          onClose: () => done(false),
        });
      } else {
        done(window.confirm(`Allow ${step.permission} action?\n\n${step.description}`));
      }
    });
  }
}

export const taskRunner = new TaskRunner();
