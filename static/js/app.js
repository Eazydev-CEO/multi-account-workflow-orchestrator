/* Multi-Account Orchestrator — shared UI behaviour (jQuery + Bootstrap). */
(function ($) {
  "use strict";

  // ------------------------------------------------------------ CSRF for AJAX
  function getCookie(name) {
    var match = document.cookie.match(new RegExp("(^| )" + name + "=([^;]+)"));
    return match ? decodeURIComponent(match[2]) : null;
  }
  $.ajaxSetup({
    beforeSend: function (xhr, settings) {
      if (!/^(GET|HEAD|OPTIONS|TRACE)$/i.test(settings.type)) {
        xhr.setRequestHeader("X-CSRFToken", getCookie("csrftoken"));
      }
    },
  });

  // ------------------------------------------------- confirm dialogs (danger)
  // Any form with [data-confirm="message"] opens a Bootstrap modal instead of
  // submitting directly. Keyboard accessible; Enter confirms, Esc cancels.
  var pendingForm = null;
  $(document).on("submit", "form[data-confirm]", function (event) {
    var form = this;
    if (form.dataset.confirmed === "1") return true;
    event.preventDefault();
    pendingForm = form;
    $("#confirmModalBody").text(form.dataset.confirm || "Are you sure?");
    var modal = bootstrap.Modal.getOrCreateInstance("#confirmModal");
    modal.show();
  });
  $(document).on("click", "#confirmModalYes", function () {
    if (pendingForm) {
      pendingForm.dataset.confirmed = "1";
      pendingForm.requestSubmit ? pendingForm.requestSubmit() : pendingForm.submit();
      pendingForm = null;
    }
    bootstrap.Modal.getOrCreateInstance("#confirmModal").hide();
  });

  // ------------------------------------------------------------ auto toasts
  $(".toast-stack .toast").each(function () {
    new bootstrap.Toast(this, { delay: 5200 }).show();
  });

  // -------------------------------------------------------- loading buttons
  $(document).on("submit", "form[data-loading]", function () {
    var $button = $(this).find("[type=submit]").first();
    if ($button.length && !$button.prop("disabled")) {
      $button.prop("disabled", true).data("orig", $button.html());
      $button.html('<span class="spinner-border spinner-border-sm me-1"></span>Working…');
      // Re-enable after 20s in case navigation didn't happen (e.g. validation error page)
      setTimeout(function () {
        $button.prop("disabled", false).html($button.data("orig"));
      }, 20000);
    }
  });

  // ---------------------------------------------------- select-all checkbox
  $(document).on("change", "[data-check-all]", function () {
    var target = $(this).data("check-all");
    $(target).prop("checked", this.checked).trigger("change");
  });
  $(document).on("change", "[data-count-into]", function () {
    var sel = $(this).data("count-into");
    var group = $("[data-count-into='" + sel + "']");
    $(sel).text(group.filter(":checked").length);
  });

  // ------------------------------------------------------------ tooltips
  $('[data-bs-toggle="tooltip"]').each(function () {
    new bootstrap.Tooltip(this);
  });
})(jQuery);
