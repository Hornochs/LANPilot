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

  // <form data-rotation>: a list of maps to put into order. The <template> holds an empty
  // entry; every entry carries its value in a hidden field, so the order of the elements is
  // what is sent.
  function rotations(root) {
    root.querySelectorAll("form[data-rotation]").forEach(function (form) {
      var list = form.querySelector(".rotation-list");
      var blank = form.querySelector("template").content.querySelector("li");
      var picker = form.querySelector("#add_map");
      var dragged = null;
      var known = {};
      if (picker) {
        picker.querySelectorAll("option").forEach(function (option) {
          known[option.value] = Object.assign({}, option.dataset);
        });
      }

      function entryOf(value) {
        return Array.prototype.filter.call(list.children, function (item) {
          return item.querySelector("input").value === value;
        })[0];
      }

      function changed() {
        form.querySelector("[data-empty]").hidden = list.children.length > 0;
        form.querySelector("[data-changed]").hidden = false;
        // They work with the list as it is stored.
        list.querySelectorAll("[data-play]").forEach(function (button) {
          button.disabled = true;
        });
      }

      function add(value) {
        var map = known[value];
        if (!map) {
          return;
        }
        var present = entryOf(value);
        if (present) {
          present.classList.add("present");
          window.setTimeout(function () {
            present.classList.remove("present");
          }, 1200);
          return;
        }
        var item = document.importNode(blank, true);
        item.querySelector("input").value = value;
        item.querySelector("strong").textContent = map.label;
        item.querySelector(".rotation-name .muted").textContent = map.type;
        if (map.image) {
          var image = document.createElement("img");
          image.src = map.image;
          image.alt = "";
          item.querySelector(".map-art").classList.add("has-image");
          item.querySelector(".map-art").appendChild(image);
        }
        list.appendChild(item);
        changed();
      }

      form.addEventListener("click", function (event) {
        var button = event.target.closest("button");
        if (!button || button.type !== "button") {
          return;
        }
        var item = button.closest("li");
        if (button.hasAttribute("data-add")) {
          add(picker.value);
        } else if (button.hasAttribute("data-add-all")) {
          // Only what the picker offers now: the maps of the chosen game type.
          Array.prototype.map
            .call(picker.options, function (option) {
              return option.value;
            })
            .filter(function (value) {
              return !entryOf(value);
            })
            .forEach(add);
        } else if (button.hasAttribute("data-clear")) {
          list.replaceChildren();
          changed();
        } else if (item && button.hasAttribute("data-remove")) {
          item.remove();
          changed();
        } else if (item && button.dataset.move) {
          var up = button.dataset.move === "-1";
          var other = up ? item.previousElementSibling : item.nextElementSibling;
          if (other) {
            list.insertBefore(item, up ? other : other.nextElementSibling);
            button.focus();
            changed();
          }
        }
      });

      list.addEventListener("dragstart", function (event) {
        dragged = event.target.closest("li");
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", "");
        dragged.classList.add("dragged");
      });
      list.addEventListener("dragover", function (event) {
        var over = event.target.closest("li");
        if (!dragged) {
          return;
        }
        event.preventDefault();
        if (over && over !== dragged) {
          var box = over.getBoundingClientRect();
          var behind = event.clientY > box.top + box.height / 2;
          list.insertBefore(dragged, behind ? over.nextElementSibling : over);
        }
      });
      list.addEventListener("drop", function (event) {
        event.preventDefault();
      });
      list.addEventListener("dragend", function () {
        if (dragged) {
          dragged.classList.remove("dragged");
          dragged = null;
          changed();
        }
      });
    });
  }

  // The console page: suggestions for the command field and the overview of all commands. Both
  // use the rows of the table in _commands.html, so the texts are there once, translated.
  var MOST_SUGGESTIONS = 50;

  function commandConsole(root) {
    var list = root.querySelector("[data-command-list]");
    var field = document.getElementById("command");
    var box = document.getElementById("command-suggestions");
    var hint = document.getElementById("command-hint");
    if (!list || !field || !box || field.hasAttribute("role")) {
      return;
    }
    var commands = Array.prototype.map.call(list.querySelectorAll("tbody tr"), function (row) {
      return {
        name: row.dataset.name,
        lower: row.dataset.name.toLowerCase(),
        text: row.textContent.toLowerCase(),
        kind: row.dataset.kind,
        row: row,
      };
    });
    var shown = [];
    var active = -1;
    field.setAttribute("role", "combobox");
    field.setAttribute("aria-autocomplete", "list");
    field.setAttribute("aria-controls", box.id);
    field.setAttribute("aria-expanded", "false");

    // Copies of what the table says about a command: its arguments, description and badges.
    function details(command) {
      var parts = document.createDocumentFragment();
      Array.prototype.forEach.call(command.row.cells, function (cell, index) {
        var part = document.createElement("span");
        part.className = index ? "muted" : "";
        Array.prototype.forEach.call(cell.childNodes, function (node) {
          if (node.nodeName !== "BUTTON") {
            part.appendChild(node.cloneNode(true));
          }
        });
        if (part.textContent.trim()) {
          parts.appendChild(part);
        }
      });
      return parts;
    }

    // Names that begin with what was typed come first, then those that contain it. The "/" of
    // Factorio's commands and a leading "_" may be left out.
    function matching(typed) {
      var starts = [];
      var contains = [];
      commands.forEach(function (command) {
        var at = command.lower.indexOf(typed);
        if (at === 0 || (at === 1 && /^[^a-z0-9]/.test(command.lower))) {
          starts.push(command);
        } else if (at > 0) {
          contains.push(command);
        }
      });
      return starts.concat(contains).slice(0, MOST_SUGGESTIONS);
    }

    function close() {
      box.hidden = true;
      active = -1;
      field.setAttribute("aria-expanded", "false");
      field.removeAttribute("aria-activedescendant");
    }

    function choose(index) {
      active = index;
      Array.prototype.forEach.call(box.children, function (item, number) {
        item.setAttribute("aria-selected", String(number === index));
      });
      if (index < 0) {
        field.removeAttribute("aria-activedescendant");
        return;
      }
      field.setAttribute("aria-activedescendant", box.children[index].id);
      box.children[index].scrollIntoView({ block: "nearest" });
    }

    // What the command in the field does, once its name is complete.
    function explain() {
      var name = field.value.trim().split(/\s+/)[0].toLowerCase();
      var command = commands.filter(function (item) {
        return item.lower === name;
      })[0];
      var about = command && details(command);
      hint.hidden = !about || !about.childNodes.length;
      if (!hint.hidden) {
        var title = document.createElement("strong");
        title.textContent = command.name;
        hint.replaceChildren(title, " ");
        Array.prototype.slice.call(about.childNodes).forEach(function (part) {
          hint.append(part, " ");
        });
      }
    }

    function suggest() {
      explain();
      var typed = field.value.replace(/^\s+/, "").toLowerCase();
      // Only the name is completed, not what follows it.
      if (!typed || /\s/.test(typed)) {
        close();
        return;
      }
      shown = matching(typed);
      if (!shown.length || (shown.length === 1 && shown[0].lower === typed)) {
        close();
        return;
      }
      box.replaceChildren.apply(
        box,
        shown.map(function (command, index) {
          var item = document.createElement("li");
          var name = document.createElement("span");
          var mark = document.createElement("mark");
          var at = command.lower.indexOf(typed);
          item.id = "command-suggestion-" + index;
          item.setAttribute("role", "option");
          mark.textContent = command.name.slice(at, at + typed.length);
          name.append(command.name.slice(0, at), mark, command.name.slice(at + typed.length));
          item.append(name, details(command));
          return item;
        })
      );
      box.hidden = false;
      box.scrollTop = 0;
      field.setAttribute("aria-expanded", "true");
      choose(-1);
    }

    function take(command) {
      field.value = command.name + " ";
      field.focus();
      field.setSelectionRange(field.value.length, field.value.length);
      close();
      explain();
    }

    field.addEventListener("input", suggest);
    field.addEventListener("blur", close);
    field.addEventListener("keydown", function (event) {
      if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey) {
        return;
      }
      if (box.hidden) {
        if (event.key === "ArrowDown") {
          suggest();
          if (!box.hidden) {
            event.preventDefault();
            choose(0);
          }
        }
        return;
      }
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        // One place more than there are suggestions: none of them chosen.
        var places = shown.length + 1;
        var step = event.key === "ArrowDown" ? 1 : -1;
        choose(((active + 1 + step + places) % places) - 1);
      } else if (event.key === "Tab" && !event.shiftKey) {
        event.preventDefault();
        take(shown[Math.max(active, 0)]);
      } else if (event.key === "Enter" && active >= 0) {
        event.preventDefault(); // takes the suggestion; the next Enter sends the command
        take(shown[active]);
      } else if (event.key === "Escape") {
        event.preventDefault();
        close();
      }
    });
    // Not "click": the field would lose the focus first, which closes the suggestions.
    box.addEventListener("mousedown", function (event) {
      event.preventDefault();
      var item = event.target.closest("li");
      if (item && event.button === 0) {
        take(shown[Array.prototype.indexOf.call(box.children, item)]);
      }
    });

    var search = list.querySelector("[data-command-search]");
    var kind = list.querySelector("[data-command-kind]");
    function filter() {
      var words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
      var found = 0;
      commands.forEach(function (command) {
        var fits =
          (!kind.value || command.kind === kind.value) &&
          words.every(function (word) {
            return command.text.indexOf(word) !== -1;
          });
        command.row.hidden = !fits;
        found += fits ? 1 : 0;
      });
      list.querySelector("[data-command-none]").hidden = found > 0;
    }
    search.addEventListener("input", filter);
    kind.addEventListener("change", filter);
    list.addEventListener("click", function (event) {
      var button = event.target.closest("tbody button");
      if (button) {
        take({ name: button.closest("tr").dataset.name });
        field.scrollIntoView({ block: "center" });
      }
    });
    explain();
    if (document.activeElement === field) {
      suggest(); // somebody was faster than the list
    }
  }

  function ready() {
    rotations(document); // before the options are filtered
    filterSelects(document); // before the pickers are built from the options
    enhance(document);
    tabs(document);
    busyForms(document);
    document.body.addEventListener("htmx:afterSwap", function (event) {
      enhance(event.detail.target);
      commandConsole(event.detail.target);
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
