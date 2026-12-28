// LANPilot's own script. The Content-Security-Policy allows no inline scripts, so all
// behaviour lives here and is attached through attributes in the markup.
(function () {
  "use strict";

  // Turn <select data-searchable> into a searchable picker (Tom Select).
  function enhance(root) {
    if (typeof TomSelect === "undefined") {
      return;
    }
    root.querySelectorAll("select[data-searchable]").forEach(function (select) {
      if (!select.tomselect) {
        new TomSelect(select, {
          maxOptions: null,
          searchField: ["text", "optgroup"],
          placeholder: select.dataset.placeholder || "",
        });
      }
    });
  }

  // <select data-filter-by="id">: only the options in the group (<optgroup data-group>) that
  // the other select names, and those in the group "" for its options with data-common.
  function filterSelects(root) {
    root.querySelectorAll("select[data-filter-by]").forEach(function (select) {
      var by = document.getElementById(select.dataset.filterBy);
      if (!by) {
        return;
      }
      var chosen = select.value;
      var groups = Array.prototype.map.call(select.querySelectorAll("optgroup"), function (group) {
        return { name: group.dataset.group, options: Array.prototype.slice.call(group.children) };
      });

      var commons = Array.prototype.filter
        .call(by.options, function (option) {
          return option.hasAttribute("data-common");
        })
        .map(function (option) {
          return option.value;
        });

      function apply() {
        var before = select.value || chosen;
        var label = before && labels[before];
        var shown = [];
        var value = by.value;
        var common = commons.indexOf(value) !== -1;
        groups.forEach(function (group) {
          if (group.name === value || (group.name === "" && common)) {
            shown = shown.concat(group.options);
          }
        });
        if (select.tomselect) {
          select.tomselect.destroy();
        }
        select.replaceChildren.apply(select, shown);
        // Keep the map if the other game type has it, too: it is another option there.
        var same = shown.filter(function (option) {
          return option.textContent === label;
        })[0];
        select.value = (same || shown[0] || { value: "" }).value;
        enhance(select.parentNode);
      }

      var labels = {};
      groups.forEach(function (group) {
        group.options.forEach(function (option) {
          labels[option.value] = option.textContent;
        });
      });
      by.addEventListener("change", apply);
      apply();
    });
  }

  // <div data-tabs> with .tab-panel children: show one at a time, named by its heading.
  function tabs(root) {
    root.querySelectorAll("[data-tabs]").forEach(function (box) {
      var panels = Array.prototype.slice.call(box.querySelectorAll(":scope > .tab-panel"));
      var list = document.createElement("div");
      list.className = "tab-list";
      list.setAttribute("role", "tablist");
      var buttons = panels.map(function (panel) {
        var button = document.createElement("button");
        button.type = "button";
        button.id = panel.id + "-button";
        button.textContent = panel.querySelector("h2").textContent;
        button.setAttribute("role", "tab");
        button.setAttribute("aria-controls", panel.id);
        panel.setAttribute("role", "tabpanel");
        panel.setAttribute("aria-labelledby", button.id);
        list.appendChild(button);
        return button;
      });

      function open(index) {
        buttons.forEach(function (button, number) {
          button.setAttribute("aria-selected", String(number === index));
          button.tabIndex = number === index ? 0 : -1;
          panels[number].hidden = number !== index;
        });
      }

      buttons.forEach(function (button, index) {
        button.addEventListener("click", function () {
          open(index);
        });
        button.addEventListener("keydown", function (event) {
          var step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
          if (step) {
            var next = (index + step + buttons.length) % buttons.length;
            open(next);
            buttons[next].focus();
          }
        });
      });
      box.insertBefore(list, panels[0]);
      box.setAttribute("data-tabs-ready", "");
      var first = panels.findIndex(function (panel) {
        return panel.hasAttribute("data-open");
      });
      open(Math.max(first, 0));
    });
  }

  // <form data-busy="text">: a slow action; show that it runs and prevent a second submit.
  function busyForms(root) {
    root.querySelectorAll("form[data-busy]").forEach(function (form) {
      form.addEventListener("submit", function () {
        var button = form.querySelector("button[type=submit]");
        if (button) {
          // Disabled after the submit has been dispatched, so the form is still sent.
          window.setTimeout(function () {
            button.disabled = true;
            button.textContent = form.dataset.busy;
          }, 0);
        }
      });
    });
  }

  function ready() {
    filterSelects(document); // before the pickers are built from the options
    enhance(document);
    tabs(document);
    busyForms(document);
    document.body.addEventListener("htmx:afterSwap", function (event) {
      enhance(event.detail.target);
    });
    // The session ended while the page was open: a reload leads to the sign-in page.
    document.body.addEventListener("htmx:responseError", function (event) {
      if (event.detail.xhr && event.detail.xhr.status === 401) {
        window.location.reload();
      }
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", ready);
  } else {
    ready();
  }
})();
