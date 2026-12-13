(() => {
  function diskDefragmentation(controls) {
    const initial = [
      "A", "A", "B", "A", "C", "C", "B", "B",
      "A", "C", "B", "A", "C", "B", "A", "C",
      "A", "B", "C", "A", ...Array(12).fill(null),
    ];
    const compact = [
      ...Array(8).fill("A"), ...Array(6).fill("B"),
      ...Array(6).fill("C"), ...Array(12).fill(null),
    ];
    const grid = controls.querySelector("[data-disk-grid]");
    const status = controls.querySelector("[data-disk-status]");
    const occupied = initial.filter(Boolean).length;

    function render(blocks, defragmented) {
      grid.replaceChildren(...blocks.map((file) => {
        const block = document.createElement("span");
        block.className = "simulation-disk-block";
        block.textContent = file || "·";
        if (file) block.dataset.file = file;
        return block;
      }));
      const runs = blocks.filter((file, index) => file && file !== blocks[index - 1]).length;
      const explanation = defragmented
        ? "The blocks of each file are now contiguous. An HDD read/write head may need to move less."
        : "The files are split into several runs. Compare their layout after defragmenting.";
      status.textContent = `${runs} file runs · ${occupied} of ${blocks.length} blocks occupied. ${explanation}`;
    }

    controls.querySelector("[data-disk-run]").addEventListener("click", () => render(compact, true));
    controls.querySelector("[data-disk-reset]").addEventListener("click", () => render(initial, false));
    render(initial, false);
  }

  function binaryConverter(controls) {
    const bitCount = Number(controls.dataset.bits);
    const maxValue = 2 ** bitCount - 1;
    const grid = controls.querySelector("[data-bit-grid]");
    const decimal = controls.querySelector("[data-binary-decimal]");
    const result = controls.querySelector("[data-binary-result]");
    decimal.max = maxValue;

    const bits = Array.from({length: bitCount}, (_, index) => {
      const weight = 2 ** (bitCount - index - 1);
      const label = document.createElement("label");
      label.className = "simulation-bit";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.setAttribute("aria-label", `Bit worth ${weight}`);
      const placeValue = document.createElement("span");
      placeValue.textContent = weight;
      label.append(placeValue, checkbox);
      grid.append(label);
      return {weight, checkbox};
    });

    function render(value) {
      for (const {weight, checkbox} of bits) checkbox.checked = Boolean(value & weight);
      decimal.removeAttribute("aria-invalid");
      result.textContent = `Binary ${value.toString(2).padStart(bitCount, "0")} equals decimal ${value}.`;
    }

    grid.addEventListener("change", () => {
      const value = bits.reduce((sum, bit) => sum + (bit.checkbox.checked ? bit.weight : 0), 0);
      decimal.value = value;
      render(value);
    });
    decimal.addEventListener("input", () => {
      const value = decimal.valueAsNumber;
      if (!Number.isInteger(value) || value < 0 || value > maxValue) {
        decimal.setAttribute("aria-invalid", "true");
        result.textContent = `Enter a whole number from 0 to ${maxValue}.`;
        return;
      }
      render(value);
    });
    render(Number(controls.dataset.value));
  }

  const operations = {
    AND: (a, b) => a && b,
    OR: (a, b) => a || b,
    XOR: (a, b) => a !== b,
    NAND: (a, b) => !(a && b),
    NOR: (a, b) => !(a || b),
    XNOR: (a, b) => a === b,
    NOT: (a) => !a,
  };

  function logicGates(controls) {
    const gate = controls.querySelector("[data-logic-gate]");
    const inputA = controls.querySelector("[data-logic-a]");
    const inputB = controls.querySelector("[data-logic-b]");
    const labelB = controls.querySelector("[data-logic-b-label]");
    const headingB = controls.querySelector("[data-logic-b-heading]");
    const truthTable = controls.querySelector("[data-logic-truth]");
    const status = controls.querySelector("[data-logic-status]");

    function render() {
      const selected = gate.value;
      const unary = selected === "NOT";
      const a = inputA.checked;
      const b = inputB.checked;
      const operate = operations[selected];
      const inputs = unary ? [[false], [true]] : [[false, false], [false, true], [true, false], [true, true]];
      labelB.hidden = unary;
      headingB.hidden = unary;

      truthTable.replaceChildren(...inputs.map((values) => {
        const row = document.createElement("tr");
        if (values[0] === a && (unary || values[1] === b)) {
          row.className = "simulation-current";
          row.setAttribute("aria-current", "true");
        }
        for (const value of [...values, operate(...values)]) {
          const cell = document.createElement("td");
          cell.textContent = Number(value);
          row.append(cell);
        }
        return row;
      }));
      const inputDescription = unary ? `A = ${Number(a)}` : `A = ${Number(a)}, B = ${Number(b)}`;
      status.textContent = `${selected} with ${inputDescription} gives output ${Number(operate(a, b))}.`;
    }

    controls.addEventListener("change", render);
    render();
  }

  const translatorPaths = {
    compiler: [
      ["Source code", "The source code describes the program."],
      ["Compile", "The compiler translates the code into another representation before that compiled code runs."],
      ["Run", "A program compiled for this machine can run again without translating its source each time."],
    ],
    interpreter: [
      ["Source code", "The interpreter receives the program as input."],
      ["Read and execute", "The interpreter reads the program and carries out its operations."],
      ["Continue", "The interpreter continues to handle instructions while the program runs."],
    ],
    hybrid: [
      ["Source code", "A language such as Java starts with source code."],
      ["Compile to bytecode", "The compiler produces instructions for a virtual machine."],
      ["Load the bytecode", "A compatible virtual machine loads the same bytecode on different platforms."],
      ["Run in the virtual machine", "The virtual machine can interpret bytecode or compile parts of it to native code as it runs."],
    ],
  };

  function translatorFlow(controls) {
    const mode = controls.querySelector("[data-translator-mode]");
    const steps = controls.querySelector("[data-translator-steps]");
    const status = controls.querySelector("[data-translator-status]");
    const back = controls.querySelector("[data-translator-back]");
    const next = controls.querySelector("[data-translator-next]");
    let position = 0;

    function render() {
      const path = translatorPaths[mode.value];
      steps.replaceChildren(...path.map(([name], index) => {
        const step = document.createElement("li");
        step.textContent = name;
        if (index === position) {
          step.className = "simulation-current";
          step.setAttribute("aria-current", "step");
        }
        return step;
      }));
      status.textContent = `Step ${position + 1} of ${path.length}. ${path[position][1]}`;
      back.disabled = position === 0;
      next.disabled = position === path.length - 1;
    }

    mode.addEventListener("change", () => {
      position = 0;
      render();
    });
    back.addEventListener("click", () => {
      position -= 1;
      render();
    });
    next.addEventListener("click", () => {
      position += 1;
      render();
    });
    render();
  }

  const initializers = new Map([
    ["disk_defragmentation", diskDefragmentation],
    ["binary_converter", binaryConverter],
    ["logic_gates", logicGates],
    ["translator_flow", translatorFlow],
  ]);

  for (const simulation of document.querySelectorAll("[data-simulation]")) {
    const initialize = initializers.get(simulation.dataset.simulation);
    const controls = simulation.querySelector("[data-sim-controls]");
    if (initialize && controls) {
      initialize(controls);
      controls.hidden = false;
    }
  }
})();
