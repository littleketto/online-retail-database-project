// Owner: Ozan Şahingöz (Ozian12125, sahingoz23)
// Contributors: Özkan Öztürk (ozturkom22)
/* ==========================================================================
   Online Retail II - generic client-side form validation
   Add class="needs-validation" to a <form> to enable it. Supported checks:
     required (whitespace-only values fail), maxlength, type="email",
     type="number" with min/max, pattern, and data-match="#otherField".
   The server still validates every request; this only gives faster feedback.
   ========================================================================== */
(function () {
    "use strict";

    var EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

    function labelFor(field) {
        var label = field.id ? document.querySelector('label[for="' + field.id + '"]') : null;
        var text = label ? label.textContent.replace("*", "").trim() : "This field";
        return text || "This field";
    }

    function feedbackFor(field) {
        var container = field.closest(".input-group") || field;
        var feedback = container.parentElement.querySelector(".invalid-feedback");
        if (!feedback) {
            feedback = document.createElement("div");
            feedback.className = "invalid-feedback";
            container.insertAdjacentElement("afterend", feedback);
        }
        return feedback;
    }

    function validateField(field) {
        if (field.disabled || field.type === "hidden" || field.type === "submit" || field.type === "button") {
            return true;
        }
        field.setCustomValidity("");
        field.classList.remove("is-invalid");

        var value = typeof field.value === "string" ? field.value.trim() : field.value;
        var message = "";

        if (field.required && field.type !== "checkbox" && field.type !== "radio" && !value) {
            message = labelFor(field) + " is required.";
        } else if (value && field.type === "email" && !EMAIL_PATTERN.test(value)) {
            message = "Enter a valid email address.";
        } else if (value && field.maxLength > 0 && value.length > field.maxLength) {
            message = labelFor(field) + " must be at most " + field.maxLength + " characters.";
        } else if (field.dataset.match) {
            var other = document.querySelector(field.dataset.match);
            if (other && other.value !== field.value) {
                message = field.dataset.matchMessage || "Values do not match.";
            }
        }

        if (message) {
            field.setCustomValidity(message);
        }
        var valid = field.checkValidity();
        if (!valid) {
            feedbackFor(field).textContent = field.validationMessage;
        }
        return valid;
    }

    function initForm(form) {
        form.setAttribute("novalidate", "");
        var fields = Array.prototype.slice.call(form.querySelectorAll("input, select, textarea"));

        form.addEventListener("submit", function (event) {
            var firstInvalid = null;
            fields.forEach(function (field) {
                if (!validateField(field) && !firstInvalid) {
                    firstInvalid = field;
                }
            });
            form.classList.add("was-validated");

            if (firstInvalid) {
                event.preventDefault();
                event.stopPropagation();
                firstInvalid.focus();
                return;
            }

            // Prevent double submissions while the request is in flight
            form.querySelectorAll('button[type="submit"]').forEach(function (button) {
                button.disabled = true;
            });
        });

        fields.forEach(function (field) {
            var revalidate = function () {
                // Clear server-side errors as soon as the user edits the field
                field.classList.remove("is-invalid");
                if (form.classList.contains("was-validated")) {
                    validateField(field);
                }
            };
            field.addEventListener("input", revalidate);
            field.addEventListener("change", revalidate);
        });
    }

    function initThemeToggle() {
        var toggleBtn = document.getElementById("themeToggle");
        if (!toggleBtn) {
            return;
        }
        var icon = toggleBtn.querySelector("[data-theme-icon]");

        function applyTheme(theme) {
            var isDark = theme === "dark";
            document.documentElement.setAttribute("data-bs-theme", isDark ? "dark" : "light");
            toggleBtn.setAttribute("aria-pressed", isDark ? "true" : "false");
            toggleBtn.setAttribute("title", isDark ? "Switch to light mode" : "Switch to dark mode");
            if (icon) {
                icon.className = isDark ? "bi bi-sun-fill" : "bi bi-moon-stars-fill";
            }
        }

        var current = document.documentElement.getAttribute("data-bs-theme") || "light";
        applyTheme(current);

        toggleBtn.addEventListener("click", function () {
            var next = document.documentElement.getAttribute("data-bs-theme") === "dark" ? "light" : "dark";
            applyTheme(next);
            try {
                localStorage.setItem("retail_theme", next);
            } catch (e) {}
        });
    }

    document.addEventListener("DOMContentLoaded", function () {
        document.querySelectorAll("form.needs-validation").forEach(initForm);
        initThemeToggle();
    });
})();
