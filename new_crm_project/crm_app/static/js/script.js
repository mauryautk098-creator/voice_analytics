$(document).ready(function () {
  // Initialize jQuery Validator
  $("#loginForm").validate({
    rules: {
      email: {
        required: true,
        email: true,
      },
      password: {
        required: true,
      },
    },

    messages: {
      email: {
        required: "Please enter your email address.",
        email: "Please enter a valid email address.",
      },
      password: {
        required: "Please enter your password.",
      },
    },

    errorPlacement: function (error, element) {
      error.insertAfter(element.parent(".input-wrapper"));
    },
    // Highlight invalid inputs
    highlight: function (element) {
      $(element).addClass("error");
    },
    // Unhighlight valid inputs
    unhighlight: function (element) {
      $(element).removeClass("error");
    },

    
  });

//   $('.input-group input[type="text"]').attr("name", "email");
//   $('.input-group input[type="password"]').attr("name", "password");
});



