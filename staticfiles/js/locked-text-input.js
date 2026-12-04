'use strict';
// The unlock button of LockedTextInputWidget (shop/admin/widgets.py) makes its read-only input editable
document.addEventListener('click', function (event) {
    const button = event.target.closest('.locked-text-input-unlock');
    if (!button) {
        return;
    }
    const input = button.previousElementSibling;
    input.readOnly = false;
    input.focus();
    button.remove();
});
