/** Run one sweep at a time, with a fresh idle interval after each completed sweep. */
export function bindGoldFoil(ink, pulseAnimation) {
  ink.addEventListener('animationend', ({animationName}) => {
    if (animationName === 'gold-foil-sweep') {
      ink.style.setProperty('--foil-rest', `${1 + Math.random() * 3}s`);
      ink.setAttribute('data-foil-rest', '');
    } else if (animationName === 'gold-foil-rest') {
      ink.removeAttribute('data-foil-rest');
    }
  });
  if (pulseAnimation) {
    const shineOnPulse = ({animationName}) => {
      if (animationName !== pulseAnimation || !ink.hasAttribute('data-foil-rest')) return;
      // The last sweep and the pulse can finish in the same frame.
      if (ink.getAnimations({subtree:true}).some(animation => animation.animationName === 'gold-foil-rest')) {
        ink.removeAttribute('data-foil-rest');
      }
    };
    ink.addEventListener('animationstart', shineOnPulse);
    ink.addEventListener('animationiteration', shineOnPulse);
  }
  ink.classList.add('gold-foil');
}
