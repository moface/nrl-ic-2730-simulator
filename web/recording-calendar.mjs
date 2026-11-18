export function mountRecordingCalendar(onChange) {
  const picker = document.querySelector('#date-picker');
  const summary = document.querySelector('#date-summary');
  const monthLabel = document.querySelector('#calendar-month');
  const days = document.querySelector('#calendar-days');
  const today = new Date();
  const format = date => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
  let selected = format(today);
  let month = new Date(today.getFullYear(), today.getMonth(), 1);
  let available = new Set();
  function choose(value) {
    selected = value;
    picker.open = false;
    render();
    onChange();
  }
  function render() {
    summary.textContent = selected || '全部日期';
    monthLabel.textContent = `${month.getFullYear()} 年 ${month.getMonth() + 1} 月`;
    const nodes = [];
    const offset = (month.getDay() + 6) % 7;
    for (let i = 0; i < offset; i++) nodes.push(document.createElement('span'));
    const total = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
    for (let day = 1; day <= total; day++) {
      const value = format(new Date(month.getFullYear(), month.getMonth(), day));
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = day;
      button.classList.toggle('has-recordings', available.has(value));
      button.setAttribute('aria-pressed', String(value === selected));
      button.setAttribute('aria-label', value + (available.has(value) ? '，有录音' : '，无录音'));
      button.addEventListener('click', () => choose(value));
      nodes.push(button);
    }
    days.replaceChildren(...nodes);
  }
  for (const [id, step] of [['previous-month', -1], ['next-month', 1]]) {
    document.querySelector('#' + id).addEventListener('click', () => {
      month = new Date(month.getFullYear(), month.getMonth() + step, 1);
      render();
    });
  }
  document.querySelector('#date-today').addEventListener('click', () => {
    month = new Date(today.getFullYear(), today.getMonth(), 1);
    choose(format(today));
  });
  document.querySelector('#date-all').addEventListener('click', () => choose(''));
  document.addEventListener('click', event => {
    if (!picker.contains(event.target)) picker.open = false;
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') picker.open = false;
  });
  render();
  return {
    get value() { return selected; },
    setDates(dates) {
      const next = new Set(dates);
      if (next.size === available.size && [...next].every(value => available.has(value))) return;
      available = next;
      render();
    },
  };
}
