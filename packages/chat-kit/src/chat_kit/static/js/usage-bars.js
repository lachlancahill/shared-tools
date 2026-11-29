// Applies the server-rendered width to every usage bar on the page.
//
// The width cannot be an inline style attribute in the template: `style-src
// 'self'` blocks those, and it does it silently - the element simply renders
// unstyled, which is why these bars all sat at zero. The CSSOM is not subject
// to the policy, so the value travels as a data attribute and is applied here.
// See research/0010.
//
// A classic deferred script rather than a module, so admin.html can use it
// without needing an import map of its own.
for (const bar of document.querySelectorAll('.usage-fill[data-percentage]')) {
  bar.style.width = `${bar.dataset.percentage}%`;
}
