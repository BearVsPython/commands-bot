    const commandList = document.querySelector("#commands");
    const variableList = document.querySelector("#variables");
    const status = document.querySelector("#status");
    const newCommandActionsList = document.querySelector("#new-command-actions");
    let commands = [];
    let actionTypes = [];
    let actionTypesByName = new Map();
    let permissions = [];
    let newCommandActions = [];
    let stateValues = {};
    let commandSaveTimer;
    let commandSaveQueue = Promise.resolve();
    let commandSaveRevision = 0;
    let commandDirty = false;
    let stateDirty = false;
    let dataLoaded = false;

    function setStatus(message, isError = false) {
      status.textContent = message;
      status.classList.toggle("error", isError);
    }

    function setEditorEnabled(enabled) {
      for (const control of document.querySelectorAll("input, textarea, select, button")) {
        if (control.id !== "reload") control.disabled = !enabled;
      }
    }

    function warnBeforeLeaving(event) {
      if (!commandDirty && !stateDirty) return;
      event.preventDefault();
      event.returnValue = "";
    }

    function makeLabel(text, control) {
      const label = document.createElement("label");
      label.textContent = text;
      label.append(control);
      return label;
    }

    function initialValueForType(type) {
      switch (type) {
        case "number": return 0;
        case "text": return "";
        case "list": return [];
        case "object": return {};
        case "boolean": return false;
        case "null": return null;
        default: throw new Error("Choose a valid state type.");
      }
    }

    function readStateForm() {
      const values = Object.create(null);
      for (const row of variableList.querySelectorAll(".variable")) {
        const name = row.dataset.name;
        try {
          values[name] = JSON.parse(row.querySelector("[data-value]").value);
        } catch {
          throw new Error(`State variable "${name}" must contain valid JSON.`);
        }
      }
      return values;
    }

    function readCommandsForm(changedRow, changedType) {
      return [...commandList.querySelectorAll(".command")].map((card) => ({
        name: card.querySelector('[data-field="name"]').value.trim(),
        permission: card.querySelector('[data-field="permission"]').value,
        enabled: card.dataset.enabled !== "false",
        actions: readActionList(card.querySelector(".actions-list"), changedRow, changedType)
      }));
    }

    function renderState() {
      variableList.replaceChildren();
      for (const [name, value] of Object.entries(stateValues)) {
        const row = document.createElement("div");
        row.className = "variable";
        row.dataset.name = name;

        const key = document.createElement("code");
        key.textContent = name;
        key.title = "Variable names cannot contain spaces; use underscores instead.";
        const valueInput = document.createElement("textarea");
        valueInput.dataset.value = "";
        valueInput.value = JSON.stringify(value, null, 2);

        const remove = document.createElement("button");
        remove.className = "danger";
        remove.type = "button";
        remove.textContent = "Remove";
        remove.addEventListener("click", () => {
          try {
            stateValues = readStateForm();
            delete stateValues[name];
            commands = readCommandsForm();
            stateDirty = true;
            render();
            setStatus("State changed. Save state to persist it.");
          } catch (error) {
            setStatus(error.message, true);
          }
        });

        row.append(key, valueInput, remove);
        variableList.append(row);
      }
    }

    function stateValueMatchesType(value, stateType) {
      switch (stateType) {
        case "number": return typeof value === "number" && Number.isFinite(value);
        case "text": return typeof value === "string";
        case "list": return Array.isArray(value);
        case "object": return value !== null && typeof value === "object" && !Array.isArray(value);
        case "boolean": return typeof value === "boolean";
        case "null": return value === null;
        default: throw new Error(`Unsupported state variable type: ${stateType}`);
      }
    }

    function stateVariableOptions(field, selectedName) {
      const candidates = Object.entries(stateValues).filter(([, value]) =>
        stateValueMatchesType(value, field.state_type)
      );
      const select = document.createElement("select");
      select.title = field.title || "Choose a state variable.";
      if (candidates.length === 0) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = field.empty_text || "Add a matching state variable first";
        select.append(option);
        return select;
      }
      for (const [name] of candidates) {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        option.selected = name === selectedName;
        select.append(option);
      }
      if (!candidates.some(([name]) => name === selectedName)) select.selectedIndex = 0;
      return select;
    }

    function actionDefinition(type) {
      const definition = actionTypesByName.get(type);
      if (!definition) throw new Error(`Unsupported action type: ${type}`);
      return definition;
    }

    function defaultActionType() {
      const type = actionTypes.find((definition) => definition.default_for_new_command)?.type
        || actionTypes[0]?.type;
      if (!type) throw new Error("No command action types are available.");
      return type;
    }

    function createDefaultAction(type) {
      const definition = actionDefinition(type);
      const action = { type };
      for (const field of definition.fields) {
        if (field.control === "state-variable") {
          action[field.name] = Object.entries(stateValues).find(([, value]) =>
            stateValueMatchesType(value, field.state_type)
          )?.[0] ?? "";
        } else if (Object.hasOwn(field, "default")) {
          action[field.name] = field.default;
        } else {
          action[field.name] = field.control === "number" ? 0 : "";
        }
      }
      return action;
    }

    function readActionList(actionsList, changedRow, changedType) {
      return [...actionsList.querySelectorAll(".action-row")].map((row) => {
        if (row === changedRow) return createDefaultAction(changedType);
        const type = row.querySelector("[data-action-type]").value;
        const definition = actionDefinition(type);
        const action = { type };
        for (const field of definition.fields) {
          const control = row.querySelector(`[data-action-field="${field.name}"]`);
          action[field.name] = field.control === "number" ? Number(control.value) : control.value;
        }
        return action;
      });
    }

    function createActionField(field, value) {
      let control;
      if (field.control === "state-variable") {
        control = stateVariableOptions(field, value);
      } else if (field.control === "textarea") {
        control = document.createElement("textarea");
      } else if (field.control === "text" || field.control === "number") {
        control = document.createElement("input");
        control.type = field.control;
      } else if (field.control === "select") {
        control = document.createElement("select");
        for (const optionData of field.options || []) {
          const option = document.createElement("option");
          option.value = optionData.value;
          option.textContent = optionData.label;
          control.append(option);
        }
      } else {
        throw new Error(`Unsupported action editor control: ${field.control}`);
      }

      control.dataset.actionField = field.name;
      if (field.control !== "state-variable" && field.control !== "select") {
        control.value = value ?? "";
      } else if (field.control === "select") {
        control.value = value ?? field.default ?? "";
      }
      if (field.title) control.title = field.title;
      if (field.placeholder) control.placeholder = field.placeholder;
      if (field.max_length !== undefined) control.maxLength = field.max_length;
      if (field.step !== undefined) control.step = field.step;
      if (field.min !== undefined) control.min = field.min;
      if (field.max !== undefined) control.max = field.max;
      const label = makeLabel(field.label, control);
      label.classList.add("action-field");
      return label;
    }

    function createActionRow(action, onRemove, onTypeChange) {
      const row = document.createElement("div");
      row.className = "action-row";

      const dragHandle = document.createElement("button");
      dragHandle.className = "secondary action-drag-handle";
      dragHandle.type = "button";
      dragHandle.draggable = true;
      dragHandle.textContent = "↕";
      dragHandle.title = "Drag to change when this action runs.";
      dragHandle.setAttribute("aria-label", "Drag to reorder action");

      const type = document.createElement("select");
      type.dataset.actionType = "";
      for (const definition of actionTypes) {
        const option = document.createElement("option");
        option.value = definition.type;
        option.textContent = definition.label;
        option.selected = action.type === definition.type;
        type.append(option);
      }
      type.title = actionDefinition(action.type).description;

      const remove = document.createElement("button");
      remove.className = "danger";
      remove.type = "button";
      remove.textContent = "Remove action";
      remove.dataset.actionRemove = "";
      remove.addEventListener("click", onRemove);
      type.addEventListener("change", () => onTypeChange(row, type.value));

      row.append(dragHandle, type);
      const definition = actionDefinition(action.type);
      for (const field of definition.fields) {
        row.append(createActionField(field, action[field.name]));
      }
      row.append(remove);
      return row;
    }

    function enableActionReordering(actionsList, onReorder) {
      let draggedActionRow;
      let actionOrderChanged = false;
      actionsList.addEventListener("dragstart", (event) => {
        const handle = event.target.closest(".action-drag-handle");
        if (!handle) return;
        draggedActionRow = handle.closest(".action-row");
        actionOrderChanged = false;
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", "action");
        draggedActionRow.classList.add("dragging");
      });
      actionsList.addEventListener("dragover", (event) => {
        if (!draggedActionRow) return;
        const targetRow = event.target.closest(".action-row");
        if (!targetRow || targetRow === draggedActionRow) return;
        event.preventDefault();
        const insertBefore = event.clientY < targetRow.getBoundingClientRect().top + targetRow.offsetHeight / 2;
        const reference = insertBefore ? targetRow : targetRow.nextElementSibling;
        if (reference === draggedActionRow) return;
        actionsList.insertBefore(draggedActionRow, reference);
        actionOrderChanged = true;
      });
      actionsList.addEventListener("drop", (event) => {
        if (draggedActionRow) event.preventDefault();
      });
      actionsList.addEventListener("dragend", () => {
        if (!draggedActionRow) return;
        draggedActionRow.classList.remove("dragging");
        draggedActionRow = undefined;
        if (actionOrderChanged) onReorder();
      });
    }

    function populatePermissionOptions(select, selectedPermission) {
      select.replaceChildren();
      select.title = permissions
        .map((permission) => `${permission.label}: ${permission.description}`)
        .join(" ");
      for (const permission of permissions) {
        const option = document.createElement("option");
        option.value = permission.value;
        option.textContent = permission.label;
        option.title = permission.description;
        option.selected = permission.value === selectedPermission;
        select.append(option);
      }
    }

    function renderNewCommandActions() {
      newCommandActionsList.replaceChildren();
      newCommandActions.forEach((action, actionIndex) => {
        newCommandActionsList.append(createActionRow(
          action,
          () => {
            try {
              newCommandActions = readActionList(newCommandActionsList);
              newCommandActions.splice(actionIndex, 1);
              renderNewCommandActions();
            } catch (error) {
              setStatus(error.message, true);
            }
          },
          (row, nextType) => {
            try {
              newCommandActions = readActionList(newCommandActionsList, row, nextType);
              renderNewCommandActions();
            } catch (error) {
              setStatus(error.message, true);
            }
          }
        ));
      });
    }

    function renderCommands() {
      commandList.replaceChildren();
      for (const [commandIndex, command] of commands.entries()) {
        const card = document.createElement("article");
        card.className = "command";
        const enabled = command.enabled !== false;
        card.dataset.enabled = String(enabled);
        card.classList.toggle("disabled", !enabled);

        const name = document.createElement("input");
        name.maxLength = 25;
        name.value = command.name;
        name.dataset.field = "name";
        name.title = "Command names cannot contain spaces and must use lowercase letters, numbers, or underscores.";

        const permission = document.createElement("select");
        permission.dataset.field = "permission";
        populatePermissionOptions(permission, command.permission);

        const details = document.createElement("div");
        details.className = "form-grid";
        details.append(
          makeLabel("Command name", name),
          makeLabel("Permission", permission)
        );

        const toggle = document.createElement("button");
        toggle.className = "secondary";
        toggle.type = "button";
        toggle.textContent = enabled ? "Disable command" : "Enable command";
        toggle.addEventListener("click", () => {
          try {
            commands = readCommandsForm();
            commands[commandIndex].enabled = !commands[commandIndex].enabled;
            renderCommands();
            scheduleCommandSave(true);
          } catch (error) {
            setStatus(error.message, true);
          }
        });
        details.append(toggle);

        const actionsHeader = document.createElement("div");
        actionsHeader.className = "actions-header";
        actionsHeader.textContent = "Actions";
        actionsHeader.title = "Actions run from top to bottom in the order shown. Drag an action to reorder it.";
        const actionsList = document.createElement("div");
        actionsList.className = "actions-list";
        actionsList.title = "Actions run from top to bottom in the order shown. Drag an action by its handle to reorder it.";
        enableActionReordering(actionsList, () => {
          try {
            commands = readCommandsForm();
            renderCommands();
            scheduleCommandSave(true);
          } catch (error) {
            setStatus(error.message, true);
          }
        });

        for (const [actionIndex, action] of command.actions.entries()) {
          actionsList.append(createActionRow(
            action,
            () => {
              try {
                commands = readCommandsForm();
                commands[commandIndex].actions.splice(actionIndex, 1);
                renderCommands();
                scheduleCommandSave(true);
              } catch (error) {
                setStatus(error.message, true);
              }
            },
            (row, nextType) => {
              try {
                commands = readCommandsForm(row, nextType);
                renderCommands();
                scheduleCommandSave(true);
              } catch (error) {
                setStatus(error.message, true);
              }
            }
          ));
        }

        const addAction = document.createElement("button");
        addAction.className = "secondary";
        addAction.type = "button";
        addAction.textContent = "Add action";
        addAction.addEventListener("click", () => {
          try {
            commands = readCommandsForm();
            commands[commandIndex].actions.push(createDefaultAction(defaultActionType()));
            renderCommands();
            scheduleCommandSave(true);
          } catch (error) {
            setStatus(error.message, true);
          }
        });

        const removeCommand = document.createElement("button");
        removeCommand.className = "danger";
        removeCommand.type = "button";
        removeCommand.textContent = "Remove command";
        removeCommand.addEventListener("click", () => {
          try {
            commands = readCommandsForm();
            commands.splice(commandIndex, 1);
            renderCommands();
            scheduleCommandSave(true);
          } catch (error) {
            setStatus(error.message, true);
          }
        });

        card.append(details, actionsHeader, actionsList, addAction, removeCommand);
        commandList.append(card);
      }
    }

    function render() {
      renderState();
      renderCommands();
    }

    async function loadAll() {
      setEditorEnabled(false);
      setStatus("Loading...");
      try {
        const [commandsResponse, stateResponse, actionTypesResponse, permissionsResponse] = await Promise.all([
          fetch("/api/commands"),
          fetch("/api/state"),
          fetch("/api/action-types"),
          fetch("/api/permissions")
        ]);
        if (!commandsResponse.ok || !stateResponse.ok || !actionTypesResponse.ok || !permissionsResponse.ok) {
          throw new Error("Could not load commands, state, action types, and permissions.");
        }
        commands = await commandsResponse.json();
        stateValues = await stateResponse.json();
        actionTypes = await actionTypesResponse.json();
        permissions = await permissionsResponse.json();
        if (!Array.isArray(actionTypes) || actionTypes.length === 0) {
          throw new Error("No command action types are available.");
        }
        if (!Array.isArray(permissions) || permissions.length === 0) {
          throw new Error("No command permissions are available.");
        }
        actionTypesByName = new Map(actionTypes.map((definition) => [definition.type, definition]));
        populatePermissionOptions(document.querySelector("#new-command-permission"), "everyone");
        commandDirty = false;
        stateDirty = false;
        dataLoaded = true;
        document.querySelector("#retry-commands").hidden = true;
        render();
        setEditorEnabled(true);
        setStatus(
          `${commands.length} commands, ${Object.keys(stateValues).length} state variables, and ${permissions.length} permissions loaded.`
        );
      } catch (error) {
        setEditorEnabled(dataLoaded);
        setStatus(error.message, true);
      }
    }

    document.querySelector("#add-variable").addEventListener("click", () => {
      try {
        const name = document.querySelector("#new-variable-name").value.trim();
        const type = document.querySelector("#new-variable-type").value;
        const value = initialValueForType(type);
        stateValues = readStateForm();
        if (!/^[a-zA-Z_][a-zA-Z0-9_]{0,49}$/.test(name)) {
          throw new Error("Variable names must start with a letter or underscore and contain only letters, numbers, or underscores.");
        }
        if (Object.hasOwn(stateValues, name)) throw new Error(`Variable "${name}" already exists.`);
        stateValues[name] = value;
        commands = readCommandsForm();
        document.querySelector("#new-variable-name").value = "";
        document.querySelector("#new-variable-type").value = "number";
        stateDirty = true;
        render();
        setStatus("Variable added. Save state to persist it.");
      } catch (error) {
        setStatus(error.message, true);
      }
    });

    document.querySelector("#save-state").addEventListener("click", async () => {
      try {
        const values = readStateForm();
        setStatus("Saving state...");
        const response = await fetch("/api/state", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(values)
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Could not save state.");
        stateValues = values;
        commands = readCommandsForm();
        stateDirty = false;
        render();
        setStatus(`${result.saved} state variables saved.`);
      } catch (error) {
        stateDirty = true;
        setStatus(error.message, true);
      }
    });

    renderNewCommandActions();
    enableActionReordering(newCommandActionsList, () => {
      try {
        newCommandActions = readActionList(newCommandActionsList);
        renderNewCommandActions();
      } catch (error) {
        setStatus(error.message, true);
      }
    });

    document.querySelector("#add-new-command-action").addEventListener("click", () => {
      try {
        newCommandActions = readActionList(newCommandActionsList);
        newCommandActions.push(createDefaultAction(defaultActionType()));
        renderNewCommandActions();
      } catch (error) {
        setStatus(error.message, true);
      }
    });

    document.querySelector("#add-command").addEventListener("click", () => {
      try {
        const name = document.querySelector("#new-command-name").value.trim();
        const permission = document.querySelector("#new-command-permission").value;
        const enabled = document.querySelector("#new-command-enabled").value === "true";
        const actions = readActionList(newCommandActionsList);
        commands = readCommandsForm();
        commands.unshift({
          name,
          permission,
          actions,
          enabled
        });
        document.querySelector("#new-command-name").value = "";
        document.querySelector("#new-command-permission").value = "everyone";
        document.querySelector("#new-command-enabled").value = "true";
        newCommandActions = [];
        renderNewCommandActions();
        renderCommands();
        scheduleCommandSave(true);
      } catch (error) {
        setStatus(error.message, true);
      }
    });

    async function saveCommands(revision) {
      let updates;
      try {
        updates = readCommandsForm();
      } catch (error) {
        if (revision === commandSaveRevision) {
          const message = `Autosave failed: ${error.message}`;
          setStatus(message, true);
        }
        return;
      }

      const save = async () => {
        try {
          const response = await fetch("/api/commands", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(updates)
          });
          const result = await response.json();
          if (!response.ok) throw new Error(result.error || "Could not save commands.");
          if (revision === commandSaveRevision) {
            commands = updates;
            commandDirty = false;
            document.querySelector("#retry-commands").hidden = true;
            setStatus(`${result.saved} commands saved.`);
          }
        } catch (error) {
          if (revision === commandSaveRevision) {
            commandDirty = true;
            document.querySelector("#retry-commands").hidden = false;
            const message = `Autosave failed: ${error.message}`;
            setStatus(message, true);
          }
        }
      };

      commandSaveQueue = commandSaveQueue.then(save, save);
      await commandSaveQueue;
    }

    function scheduleCommandSave(immediate = false) {
      commandDirty = true;
      const revision = ++commandSaveRevision;
      document.querySelector("#retry-commands").hidden = true;
      if (commandSaveTimer) clearTimeout(commandSaveTimer);
      setStatus(immediate ? "Saving command changes..." : "Command changes pending...");
      if (!immediate) {
        commandSaveTimer = setTimeout(() => {
          commandSaveTimer = undefined;
          void saveCommands(revision);
        }, 600);
        return;
      }
      return saveCommands(revision);
    }

    commandList.addEventListener("input", () => scheduleCommandSave());
    commandList.addEventListener("change", () => scheduleCommandSave());
    variableList.addEventListener("input", () => {
      stateDirty = true;
      setStatus("State changes pending. Save state to persist them.");
    });

    document.querySelector("#retry-commands").addEventListener("click", () => {
      scheduleCommandSave(true);
    });
    document.querySelector("#reload").addEventListener("click", async () => {
      if (stateDirty) {
        setStatus("Save state changes before reloading.");
        return;
      }
      if (commandSaveTimer) {
        clearTimeout(commandSaveTimer);
        commandSaveTimer = undefined;
      }
      if (commandDirty) {
        await scheduleCommandSave(true);
        if (commandDirty) return;
      }
      loadAll();
    });
    window.addEventListener("beforeunload", warnBeforeLeaving);
    loadAll();
