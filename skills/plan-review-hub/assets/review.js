/* Review pages only. A fold of hidden lines is in both roots of a file: opening one opens its twin. */
document.addEventListener('toggle', e => {
  const d = e.target;
  if (d.matches?.('.hid')) {
    d.closest('.rd').querySelectorAll('.hid[data-g="' + d.dataset.g + '"]').forEach(t => { if (t.open !== d.open) t.open = d.open; });
  }
}, true);

const reviewForm = document.getElementById('fbform');
const reviewNotice = document.getElementById('review-generation-notice');
if (reviewNotice) reviewForm.reviewSaved = ({verdict}, {currentReviewGeneration: current}) => {
  const given = reviewForm.reviewGeneration.value;
  reviewNotice.hidden = !(verdict && current && given !== current);
  reviewNotice.textContent = reviewNotice.hidden ? '' : 'Given on ' + given + '; the head is now ' + current;
};
